from __future__ import annotations

from bisect import bisect_right
import json
from pathlib import Path
import re
from typing import Any

import requests

from config import BASE_DIR
from models import LyricGroup, LyricLine, LyricsResult, TrackInfo

USER_AGENT = "SpotifyLyricsDiscordRPC/1.0 (https://github.com/local/spotify-lyrics-rpc)"
DEFAULT_CACHE_PATH = BASE_DIR / ".lyrics_cache.json"

_TIMESTAMP_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_OFFSET_RE = re.compile(r"\[offset:\s*([+-]?\d+)\s*\]", re.IGNORECASE)
_CLEAN_TITLE_PATTERNS = [
    re.compile(r"\s*[\(\[](?:feat\.?|ft\.?|featuring)\s+[^\)\]]+[\)\]]", re.IGNORECASE),
    re.compile(
        r"\s*[\(\[](?:\d{4}\s+)?(?:remaster(?:ed)?|deluxe|bonus track|radio edit|single version|album version|explicit|clean|live|acoustic|mono|stereo)[^\)\]]*[\)\]]",
        re.IGNORECASE,
    ),
    re.compile(
        r"\s*-\s*(?:\d{4}\s+)?(?:remaster(?:ed)?(?:\s+\d{4})?|radio edit|single version|bonus track|live.*|acoustic.*|mono|stereo)$",
        re.IGNORECASE,
    ),
]


def clean_title(title: str) -> str:
    cleaned = title.strip()
    for pattern in _CLEAN_TITLE_PATTERNS:
        cleaned = pattern.sub("", cleaned).strip()
    return cleaned or title.strip()


def primary_artist(artist: str) -> str:
    for sep in (", ", " & ", " feat. ", " ft. ", " x "):
        if sep in artist:
            first = artist.split(sep, 1)[0].strip()
            if first:
                return first
    return artist.strip()


def parse_lrc(lrc_text: str) -> list[LyricLine]:
    """Parses standard LRC synced lyrics into a sorted list of LyricLine items."""
    if not lrc_text:
        return []

    offset_ms = 0
    lines: list[LyricLine] = []

    for raw_line in lrc_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue

        offset_match = _OFFSET_RE.fullmatch(line)
        if offset_match:
            try:
                offset_ms = int(offset_match.group(1))
            except ValueError:
                pass
            continue

        matches = list(_TIMESTAMP_RE.finditer(line))
        if not matches:
            continue

        text = _TIMESTAMP_RE.sub("", line).strip()
        # Collapse excessive whitespace inside a line.
        text = re.sub(r"\s+", " ", text)

        for match in matches:
            minutes = int(match.group(1))
            seconds = int(match.group(2))
            frac = match.group(3) or "0"
            if len(frac) == 1:
                ms = int(frac) * 100
            elif len(frac) == 2:
                ms = int(frac) * 10
            else:
                ms = int(frac[:3])
            time_ms = max(0, (minutes * 60 + seconds) * 1000 + ms - offset_ms)
            lines.append(LyricLine(time_ms=time_ms, text=text))

    lines.sort(key=lambda item: item.time_ms)
    return lines


def is_word_by_word_lines(lines: list[LyricLine]) -> bool:
    """Detects karaoke-style LRC files where almost every timestamp holds a single word."""
    non_empty = [line for line in lines if line.text]
    if len(non_empty) < 12:
        return False
    single_word_ratio = sum(1 for line in non_empty if len(line.text.split()) <= 1) / len(non_empty)
    avg_words = sum(len(line.text.split()) for line in non_empty) / len(non_empty)
    return single_word_ratio >= 0.55 and avg_words <= 1.8


def is_word_by_word_text(synced_raw: str) -> bool:
    if not synced_raw:
        return False
    return is_word_by_word_lines(parse_lrc(synced_raw))


def merge_word_by_word_lines(
    lines: list[LyricLine],
    gap_ms: int = 850,
    max_words: int = 9,
    max_chars: int = 52,
) -> list[LyricLine]:
    """Merges word-by-word LRC entries into readable phrase lines when no line-synced LRC exists."""
    non_empty = [line for line in lines if line.text]
    if not non_empty:
        return []

    merged: list[LyricLine] = []
    start_ms = non_empty[0].time_ms
    prev_ms = non_empty[0].time_ms
    words: list[str] = [non_empty[0].text]

    for line in non_empty[1:]:
        current_text = " ".join(words)
        candidate_text = f"{current_text} {line.text}"
        should_split = (
            (line.time_ms - prev_ms) >= gap_ms
            or len(words) >= max_words
            or len(candidate_text) > max_chars
        )
        if should_split:
            merged.append(LyricLine(time_ms=start_ms, text=current_text))
            start_ms = line.time_ms
            words = [line.text]
        else:
            words.append(line.text)
        prev_ms = line.time_ms

    if words:
        merged.append(LyricLine(time_ms=start_ms, text=" ".join(words)))
    return merged


def get_active_lyric_index(lines: list[LyricLine], position_ms: int) -> int:
    """Returns the index of the active lyric line for position_ms, or -1 if before the first line."""
    if not lines:
        return -1
    timestamps = [line.time_ms for line in lines]
    return bisect_right(timestamps, position_ms) - 1


def get_current_lyric(lyrics: LyricsResult, position_ms: int, offset_ms: int = 0) -> tuple[str | None, str | None]:
    """Returns (current_line, next_line) for the given playback position."""
    if not lyrics.is_synced or not lyrics.lines:
        return None, None

    effective_pos = max(0, position_ms + offset_ms)
    idx = get_active_lyric_index(lyrics.lines, effective_pos)
    if idx < 0:
        next_text = next((line.text for line in lyrics.lines if line.text), None)
        return None, next_text

    current_text = lyrics.lines[idx].text or None
    next_text = None
    for candidate in lyrics.lines[idx + 1 :]:
        if candidate.text:
            next_text = candidate.text
            break
    return current_text, next_text


def get_lyric_group(
    lyrics: LyricsResult,
    position_ms: int,
    window_ms: int,
    offset_ms: int = 0,
    lead_ms: int = 0,
    prefix: str = "♪ ",
    separator: str = " / ",
    max_lines: int = 4,
    max_chars: int = 128,
    enabled: bool = True,
    stacked: bool = False,
) -> LyricGroup | None:
    """Packs lyric lines that start within the next RPC rate-limit window so updates hit on time.

    Returns None when before the first lyric line or when synced lyrics are unavailable.
    """
    if not lyrics.is_synced or not lyrics.lines:
        return None

    non_empty = [line for line in lyrics.lines if line.text]
    if not non_empty:
        return None

    effective_pos = max(0, position_ms + offset_ms + lead_ms)
    start_idx = get_active_lyric_index(non_empty, effective_pos)
    if start_idx < 0:
        return None

    first_line = non_empty[start_idx]
    collected: list[str] = [first_line.text]
    end_idx = start_idx

    if enabled and window_ms > 0:
        # Base the rate-limit window on when the packet is sent (now vs. line start).
        target_ready_ms = max(first_line.time_ms, effective_pos) + window_ms
        # Reserve space for prefix inside Discord's 128-character limit.
        budget = max(16, max_chars - len(prefix))

        for idx in range(start_idx + 1, len(non_empty)):
            candidate_line = non_empty[idx]
            if candidate_line.time_ms >= target_ready_ms:
                break
            if max_lines > 0 and len(collected) >= max_lines:
                break
            if stacked:
                # In stacked mode, keep at most 2 clean lyric rows (state and large_text) without slashes.
                if len(collected) >= 2:
                    break
                if len(candidate_line.text) > max_chars:
                    break
            else:
                candidate_text = separator.join([*collected, candidate_line.text])
                if len(candidate_text) > budget:
                    break
            collected.append(candidate_line.text)
            end_idx = idx

    next_time_ms = non_empty[end_idx + 1].time_ms if (end_idx + 1) < len(non_empty) else None
    return LyricGroup(
        text=separator.join(collected),
        start_idx=start_idx,
        end_idx=end_idx,
        start_time_ms=first_line.time_ms,
        next_time_ms=next_time_ms,
        line_count=len(collected),
        lines=tuple(collected),
    )


class LyricsClient:
    """Fetches synced lyrics from LRCLIB with clean fallbacks and optional disk caching."""

    GET_URL = "https://lrclib.net/api/get"
    SEARCH_URL = "https://lrclib.net/api/search"

    def __init__(self, use_disk_cache: bool = True, cache_path: Path = DEFAULT_CACHE_PATH) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": USER_AGENT})
        self.use_disk_cache = use_disk_cache
        self.cache_path = cache_path
        self._memory_cache: dict[str, LyricsResult] = {}
        self._disk_cache: dict[str, dict[str, Any]] = {}
        if self.use_disk_cache:
            self._load_disk_cache()

    def _load_disk_cache(self) -> None:
        if not self.cache_path.exists():
            return
        try:
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                self._disk_cache = raw
        except Exception:
            self._disk_cache = {}

    def _save_disk_cache(self) -> None:
        if not self.use_disk_cache:
            return
        try:
            # Keep cache bounded so it never grows indefinitely.
            if len(self._disk_cache) > 500:
                keys = list(self._disk_cache.keys())[-500:]
                self._disk_cache = {k: self._disk_cache[k] for k in keys}
            self.cache_path.write_text(
                json.dumps(self._disk_cache, ensure_ascii=False), encoding="utf-8"
            )
        except Exception:
            pass

    @staticmethod
    def _from_payload(payload: dict[str, Any], source: str) -> LyricsResult:
        instrumental = bool(payload.get("instrumental"))
        synced_raw = payload.get("syncedLyrics") or ""
        plain_raw = payload.get("plainLyrics") or None
        lines = parse_lrc(synced_raw) if isinstance(synced_raw, str) else []
        if lines:
            if is_word_by_word_lines(lines):
                lines = merge_word_by_word_lines(lines)
                source = f"{source} (merged)"
            return LyricsResult(
                lines=lines,
                is_synced=True,
                is_instrumental=instrumental,
                plain_lyrics=plain_raw,
                source=source,
            )
        return LyricsResult(
            lines=[],
            is_synced=False,
            is_instrumental=instrumental,
            plain_lyrics=plain_raw,
            source=source if (instrumental or plain_raw) else "none",
        )

    @staticmethod
    def _candidate_quality(item: dict[str, Any] | None, target_duration_s: float) -> tuple[int, int, int, int, float]:
        if not item:
            return (0, 0, 0, 0, -1e9)
        synced_raw = item.get("syncedLyrics") or ""
        has_synced = 1 if (isinstance(synced_raw, str) and bool(parse_lrc(synced_raw))) else 0
        is_line_synced = 1 if (has_synced and not is_word_by_word_text(synced_raw)) else 0
        has_plain = 1 if (item.get("plainLyrics") or item.get("instrumental")) else 0
        dur = item.get("duration")
        if target_duration_s > 0 and isinstance(dur, (int, float)):
            diff = abs(float(dur) - target_duration_s)
            dur_ok = 1 if diff <= 10.0 else 0
            dur_penalty = -diff
        else:
            dur_ok = 1
            dur_penalty = 0.0
        return (has_synced, dur_ok, is_line_synced, has_plain, dur_penalty)

    def _pick_best_search_match(
        self, items: list[dict[str, Any]], target_duration_s: float
    ) -> dict[str, Any] | None:
        if not items:
            return None

        best = max(items, key=lambda item: self._candidate_quality(item, target_duration_s))
        # Reject absurd duration mismatches when we know target duration.
        dur = best.get("duration")
        if target_duration_s > 0 and isinstance(dur, (int, float)):
            if abs(float(dur) - target_duration_s) > 15 and not best.get("syncedLyrics"):
                return None
        return best

    def _query_get(self, track: str, artist: str, album: str, duration_s: int) -> dict[str, Any] | None:
        params: dict[str, Any] = {"track_name": track, "artist_name": artist}
        if album:
            params["album_name"] = album
        if duration_s > 0:
            params["duration"] = duration_s
        try:
            resp = self.session.get(self.GET_URL, params=params, timeout=6)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, dict):
                    return data
        except requests.RequestException:
            pass
        return None

    def _query_search(self, params: dict[str, str], target_duration_s: float) -> dict[str, Any] | None:
        try:
            resp = self.session.get(self.SEARCH_URL, params=params, timeout=6)
            if resp.status_code == 200:
                data = resp.json()
                if isinstance(data, list):
                    return self._pick_best_search_match(data, target_duration_s)
        except requests.RequestException:
            pass
        return None

    def fetch(self, track: TrackInfo) -> LyricsResult:
        key = track.track_key
        if key in self._memory_cache:
            return self._memory_cache[key]

        duration_s = round(track.duration_ms / 1000) if track.duration_ms > 0 else 0
        c_title = clean_title(track.title)
        p_artist = primary_artist(track.artist)

        payload: dict[str, Any] | None = None

        if self.use_disk_cache and key in self._disk_cache:
            cached_payload = self._disk_cache[key]
            cached_synced = cached_payload.get("syncedLyrics") or ""
            # Only trust cache immediately if it isn't word-by-word karaoke LRC.
            if not (isinstance(cached_synced, str) and is_word_by_word_text(cached_synced)):
                result = self._from_payload(cached_payload, source="lrclib (cache)")
                self._memory_cache[key] = result
                return result
            payload = cached_payload

        def has_line_synced(item: dict[str, Any] | None) -> bool:
            return self._candidate_quality(item, float(duration_s))[2] == 1

        def consider(candidate: dict[str, Any] | None) -> None:
            nonlocal payload
            if not candidate:
                return
            if self._candidate_quality(candidate, float(duration_s)) > self._candidate_quality(
                payload, float(duration_s)
            ):
                payload = candidate

        # 1. Exact match via /api/get.
        if track.title and track.artist and not has_line_synced(payload):
            consider(self._query_get(track.title, track.artist, track.album, duration_s))

        # 2. Exact match with cleaned title & primary artist.
        if not has_line_synced(payload):
            if c_title != track.title or p_artist != track.artist:
                consider(self._query_get(c_title, p_artist, "", duration_s))

        # 3. Search fallback with track/artist (also upgrades word-by-word LRC to line-by-line).
        if not has_line_synced(payload):
            consider(
                self._query_search(
                    {"track_name": c_title, "artist_name": p_artist},
                    target_duration_s=float(duration_s),
                )
            )

        # 4. Free-text search fallback.
        if not has_line_synced(payload):
            query = f"{p_artist} {c_title}".strip()
            if query:
                consider(self._query_search({"q": query}, target_duration_s=float(duration_s)))

        if payload:
            result = self._from_payload(payload, source="lrclib")
            self._memory_cache[key] = result
            if self.use_disk_cache:
                self._disk_cache[key] = {
                    "instrumental": bool(payload.get("instrumental")),
                    "syncedLyrics": payload.get("syncedLyrics") or "",
                    "plainLyrics": payload.get("plainLyrics") or "",
                }
                self._save_disk_cache()
            return result

        empty = LyricsResult(source="none")
        # Cache misses only in memory so a transient network issue can retry next restart.
        self._memory_cache[key] = empty
        return empty
