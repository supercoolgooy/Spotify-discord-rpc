from __future__ import annotations

from dataclasses import dataclass
from difflib import SequenceMatcher
import re
from typing import Any

import requests

from lyrics import clean_title, primary_artist
from models import TrackInfo

_NORMALIZE_RE = re.compile(r"[^\w\s]", re.UNICODE)
_WHITESPACE_RE = re.compile(r"\s+")
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:,|&|\bfeat\.?|\bft\.?|\bx\b)\s*", re.IGNORECASE)
_VARIANT_WORDS = {
    "slowed",
    "reverb",
    "sped",
    "speed",
    "remix",
    "nightcore",
    "instrumental",
    "karaoke",
    "cover",
    "live",
    "acoustic",
    "demo",
    "8d",
}
_MIN_MATCH_SCORE = 60.0
_STRONG_MATCH_SCORE = 110.0


def _normalize(text: str) -> str:
    value = (text or "").lower().replace("’", "'").replace("‘", "'")
    value = _NORMALIZE_RE.sub(" ", value)
    return _WHITESPACE_RE.sub(" ", value).strip()


def _split_artists(artist: str) -> list[str]:
    parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(artist or "") if p.strip()]
    seen: set[str] = set()
    result: list[str] = []
    for part in parts:
        key = _normalize(part)
        if key and key not in seen:
            seen.add(key)
            result.append(part)
    return result


def _title_tokens(text: str) -> set[str]:
    return {tok for tok in _normalize(text).split() if tok}


def _has_extra_number_suffix(target_norm: str, cand_norm: str) -> bool:
    target_parts = target_norm.split()
    cand_parts = cand_norm.split()
    if len(cand_parts) <= len(target_parts):
        return False
    return cand_parts[-1].isdigit() and (not target_parts or target_parts[-1] != cand_parts[-1])


@dataclass(frozen=True, slots=True)
class _ArtworkCandidate:
    url: str
    score: float
    provider: str  # "itunes" | "deezer"


def score_artwork_candidate(
    track: TrackInfo,
    cand_title: str,
    cand_artist: str,
    cand_album: str = "",
    cand_duration_ms: int = 0,
) -> float | None:
    """Scores how well a search result matches track. Returns None for unrelated tracks."""
    target_title_norm = _normalize(track.title)
    target_title_clean = _normalize(clean_title(track.title))
    cand_title_norm = _normalize(cand_title)
    cand_title_clean = _normalize(clean_title(cand_title))

    if not target_title_clean or not cand_title_clean:
        return None

    # 1. Title score (required).
    title_score = 0.0
    title_exact = False
    if cand_title_norm == target_title_norm:
        title_score = 60.0
        title_exact = True
    elif cand_title_clean == target_title_clean:
        title_score = 52.0
        title_exact = True
    else:
        ratio = SequenceMatcher(None, target_title_clean, cand_title_clean).ratio()
        target_toks = _title_tokens(target_title_clean)
        cand_toks = _title_tokens(cand_title_clean)
        if target_toks and target_toks.issubset(cand_toks) and len(target_title_clean) >= 3:
            title_score = 38.0
        elif ratio >= 0.78:
            title_score = 25.0 + (ratio - 0.78) * 60.0
        else:
            return None

    # Reject sequel numbers (e.g. "i hait it 2" for "i hait it") — different track & cover.
    if _has_extra_number_suffix(target_title_norm, cand_title_norm):
        return None

    # Reject unwanted variants (slowed/remix/live/cover) unless requested by the track itself.
    target_all_toks = _title_tokens(target_title_norm)
    cand_all_toks = _title_tokens(cand_title_norm)
    if (cand_all_toks - target_all_toks) & _VARIANT_WORDS:
        return None

    # 2. Artist score (required unless exact title + exact album + matching duration).
    target_artists = [_normalize(a) for a in _split_artists(track.artist)]
    target_artists = [a for a in target_artists if a]
    cand_artist_norm = _normalize(cand_artist)
    cand_artists = [_normalize(a) for a in _split_artists(cand_artist)]

    artist_score = 0.0
    for ta in target_artists:
        if ta == cand_artist_norm or ta in cand_artists:
            artist_score = max(artist_score, 50.0)
        elif len(ta) >= 3 and (ta in cand_artist_norm or cand_artist_norm in ta):
            artist_score = max(artist_score, 35.0)

    # 3. Album bonus.
    target_album_norm = _normalize(track.album)
    cand_album_norm = _normalize(cand_album)
    album_bonus = 0.0
    album_exact = False
    if target_album_norm and cand_album_norm:
        if target_album_norm == cand_album_norm:
            album_bonus = 20.0
            album_exact = True
        elif target_album_norm in cand_album_norm or cand_album_norm in target_album_norm:
            album_bonus = 10.0

    # 4. Duration bonus / penalty.
    duration_delta = 0.0
    duration_close = False
    if track.duration_ms > 0 and cand_duration_ms > 0:
        diff_s = abs(cand_duration_ms - track.duration_ms) / 1000.0
        if diff_s <= 2.5:
            duration_delta = 20.0
            duration_close = True
        elif diff_s <= 5.0:
            duration_delta = 10.0
            duration_close = True
        elif diff_s > 20.0:
            duration_delta = -20.0

    if artist_score == 0.0:
        if not (title_exact and album_exact and duration_close):
            return None

    total = title_score + artist_score + album_bonus + duration_delta
    if total < _MIN_MATCH_SCORE:
        return None
    return total


class ArtworkClient:
    """Fetches verified album cover art URLs from keyless APIs (iTunes + Deezer)."""

    ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
    DEEZER_SEARCH_URL = "https://api.deezer.com/search"

    def __init__(self) -> None:
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "SpotifyLyricsDiscordRPC/1.0"})
        self._cache: dict[str, str | None] = {}

    def fetch(self, track: TrackInfo) -> str | None:
        if track.artwork_url:
            return track.artwork_url

        key = track.track_key
        if key in self._cache:
            return self._cache[key]

        queries = self._build_queries(track)
        if not queries:
            return None

        best: _ArtworkCandidate | None = None

        for query in queries:
            cand = self._best_from_itunes(query, track)
            if cand and (best is None or cand.score > best.score):
                best = cand
            if best and best.score >= _STRONG_MATCH_SCORE:
                break

        if not (best and best.score >= _STRONG_MATCH_SCORE):
            for query in queries:
                cand = self._best_from_deezer(query, track)
                if cand and (
                    best is None
                    or cand.score > best.score
                    or (cand.score == best.score and best.provider != "itunes")
                ):
                    best = cand
                if best and best.score >= _STRONG_MATCH_SCORE:
                    break

        url = best.url if best else None
        self._cache[key] = url
        return url

    @staticmethod
    def _build_queries(track: TrackInfo) -> list[str]:
        c_title = clean_title(track.title)
        artists = _split_artists(track.artist)
        queries: list[str] = []

        def add(q: str) -> None:
            q = q.strip()
            if q and q.lower() not in {x.lower() for x in queries}:
                queries.append(q)

        if artists:
            add(f"{artists[0]} {c_title}")
            if len(artists) > 1:
                add(f"{artists[1]} {c_title}")
        else:
            add(f"{primary_artist(track.artist)} {c_title}")
        return queries

    def _best_from_itunes(self, query: str, track: TrackInfo) -> _ArtworkCandidate | None:
        try:
            resp = self.session.get(
                self.ITUNES_SEARCH_URL,
                params={"term": query, "entity": "song", "limit": 10},
                timeout=5,
            )
            if not resp.ok:
                return None
            results: list[dict[str, Any]] = resp.json().get("results") or []
            best: _ArtworkCandidate | None = None
            for item in results:
                artwork = item.get("artworkUrl100")
                if not isinstance(artwork, str) or not artwork:
                    continue
                score = score_artwork_candidate(
                    track=track,
                    cand_title=str(item.get("trackName") or ""),
                    cand_artist=str(item.get("artistName") or ""),
                    cand_album=str(item.get("collectionName") or ""),
                    cand_duration_ms=int(item.get("trackTimeMillis") or 0),
                )
                if score is None:
                    continue
                url = artwork.replace("100x100bb", "600x600bb")
                if best is None or score > best.score:
                    best = _ArtworkCandidate(url=url, score=score, provider="itunes")
            return best
        except Exception:
            return None

    def _best_from_deezer(self, query: str, track: TrackInfo) -> _ArtworkCandidate | None:
        try:
            resp = self.session.get(
                self.DEEZER_SEARCH_URL,
                params={"q": query, "limit": 10},
                timeout=5,
            )
            if not resp.ok:
                return None
            items: list[dict[str, Any]] = resp.json().get("data") or []
            best: _ArtworkCandidate | None = None
            for item in items:
                album = item.get("album") or {}
                cover = album.get("cover_big") or album.get("cover_medium")
                if not isinstance(cover, str) or not cover:
                    continue
                artist_obj = item.get("artist") or {}
                score = score_artwork_candidate(
                    track=track,
                    cand_title=str(item.get("title") or ""),
                    cand_artist=str(artist_obj.get("name") or ""),
                    cand_album=str(album.get("title") or ""),
                    cand_duration_ms=int(item.get("duration") or 0) * 1000,
                )
                if score is None:
                    continue
                if best is None or score > best.score:
                    best = _ArtworkCandidate(url=cover, score=score, provider="deezer")
            return best
        except Exception:
            return None
