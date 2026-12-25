from __future__ import annotations

from dataclasses import dataclass, field
import time


@dataclass(slots=True)
class TrackInfo:
    title: str
    artist: str
    album: str = ""
    duration_ms: int = 0
    position_ms: int = 0
    is_playing: bool = False
    sampled_at: float = field(default_factory=time.monotonic)
    track_url: str | None = None
    artwork_url: str | None = None
    source: str = "smtc"

    @property
    def track_key(self) -> str:
        return f"{self.artist.strip().lower()}::{self.title.strip().lower()}"

    def estimated_position_ms(self, now_mono: float | None = None) -> int:
        if not self.is_playing:
            return max(0, min(self.position_ms, self.duration_ms) if self.duration_ms > 0 else self.position_ms)
        now = time.monotonic() if now_mono is None else now_mono
        elapsed_ms = max(0, int((now - self.sampled_at) * 1000))
        pos = self.position_ms + elapsed_ms
        if self.duration_ms > 0:
            return min(pos, self.duration_ms)
        return max(0, pos)


@dataclass(frozen=True, slots=True)
class LyricLine:
    time_ms: int
    text: str


@dataclass(frozen=True, slots=True)
class LyricGroup:
    text: str
    start_idx: int
    end_idx: int
    start_time_ms: int
    next_time_ms: int | None
    line_count: int
    lines: tuple[str, ...] = ()


@dataclass(slots=True)
class LyricsResult:
    lines: list[LyricLine] = field(default_factory=list)
    is_synced: bool = False
    is_instrumental: bool = False
    plain_lyrics: str | None = None
    source: str = "none"


@dataclass(slots=True)
class RpcState:
    details: str
    state: str
    large_image: str | None = None
    large_text: str | None = None
    small_image: str | None = None
    small_text: str | None = None
    start: int | None = None
    end: int | None = None
    buttons: list[dict[str, str]] | None = None
    status_display_type: str = "details"
    lyric_line: str | None = None
