from __future__ import annotations

import time
from typing import Any

from pypresence import Presence
from pypresence.exceptions import DiscordNotFound, InvalidPipe, PipeClosed, PyPresenceException
from pypresence.types import ActivityType, StatusDisplayType

from config import AppConfig
from i18n import resolve_button_label, t
from models import LyricsResult, RpcState, TrackInfo

_STATUS_MAP = {
    "name": StatusDisplayType.NAME,
    "state": StatusDisplayType.STATE,
    "details": StatusDisplayType.DETAILS,
}

_ACTIVITY_MAP = {
    "listening": ActivityType.LISTENING,
    "playing": ActivityType.PLAYING,
}


def clamp_discord_text(text: str | None, fallback: str = "") -> str | None:
    """Discord requires Rich Presence text fields to be between 2 and 128 characters."""
    value = (text or "").strip()
    if not value:
        value = fallback.strip()
    if not value:
        return None
    if len(value) == 1:
        value = f"{value} "
    if len(value) > 128:
        value = value[:125].rstrip() + "..."
    return value


def build_rpc_state(
    track: TrackInfo,
    lyrics: LyricsResult,
    current_lyric: str | None,
    artwork_url: str | None,
    cfg: AppConfig,
    lyric_lines: tuple[str, ...] | None = None,
) -> RpcState | None:
    if not track.is_playing and not cfg.show_paused:
        return None

    artist_text = track.artist or "Spotify"
    album_suffix = f" • {track.album}" if track.album else ""
    fallback_state = f"{artist_text}{album_suffix}"
    track_label = f"{artist_text} - {track.title}" if track.title else artist_text
    album_label = f"{artist_text} — {track.album}" if track.album else artist_text
    stacked_lines = tuple(line.strip() for line in (lyric_lines or ()) if line and line.strip())

    if cfg.display_mode == "stacked_lyrics":
        # Top row (bold): "Artist - Title". Rows 2 & 3 (same regular font): lyric lines only.
        details = clamp_discord_text(track_label, fallback="Spotify") or "Spotify"
        if track.is_playing and stacked_lines:
            if len(stacked_lines) == 1:
                state = clamp_discord_text(stacked_lines[0], fallback=track.title) or track.title
                large_text = None
            else:
                state = clamp_discord_text(stacked_lines[0], fallback=track.title) or track.title
                large_text = clamp_discord_text(stacked_lines[1])
        elif not track.is_playing:
            paused_text = (
                t(cfg.language, "rpc_paused_line", lyric=current_lyric)
                if current_lyric
                else t(cfg.language, "rpc_paused")
            )
            state = clamp_discord_text(paused_text, fallback=t(cfg.language, "rpc_paused")) or t(
                cfg.language, "rpc_paused"
            )
            large_text = None
        elif lyrics.is_instrumental:
            state = t(cfg.language, "rpc_instrumental")
            large_text = None
        else:
            state = clamp_discord_text(current_lyric, fallback=track.title or "♪ ...") or "♪ ..."
            large_text = None
    else:
        if not track.is_playing:
            lyric_display = (
                t(cfg.language, "rpc_paused_line", lyric=current_lyric)
                if current_lyric
                else t(cfg.language, "rpc_paused_artist", artist=artist_text)
            )
        elif current_lyric:
            lyric_display = f"{cfg.lyric_prefix}{current_lyric}"
        elif lyrics.is_instrumental:
            lyric_display = t(cfg.language, "rpc_instrumental")
        else:
            lyric_display = fallback_state

        if cfg.display_mode == "lyric_and_track":
            details = clamp_discord_text(lyric_display, fallback=track.title) or track.title
            state = clamp_discord_text(track_label, fallback=artist_text) or artist_text
        else:
            details = clamp_discord_text(track.title, fallback="Spotify") or "Spotify"
            state = clamp_discord_text(lyric_display, fallback=fallback_state) or fallback_state

        large_text = clamp_discord_text(album_label)

    large_image = artwork_url or (cfg.default_large_image.strip() or None)

    small_image = None
    small_text = None
    if track.is_playing and cfg.small_image_playing:
        small_image = cfg.small_image_playing.strip()
        small_text = t(cfg.language, "rpc_small_playing")
    elif not track.is_playing and cfg.small_image_paused:
        small_image = cfg.small_image_paused.strip()
        small_text = t(cfg.language, "rpc_small_paused")

    start_ts: int | None = None
    end_ts: int | None = None
    if cfg.show_progress_bar and track.is_playing and track.duration_ms > 0:
        pos_ms = track.estimated_position_ms()
        now_s = time.time()
        start_ts = int(now_s - (pos_ms / 1000.0))
        end_ts = int(start_ts + (track.duration_ms / 1000.0))

    buttons: list[dict[str, str]] | None = None
    if cfg.show_spotify_button and track.track_url:
        buttons = [{"label": resolve_button_label(cfg.button_label, cfg.language), "url": track.track_url}]

    return RpcState(
        details=details,
        state=state,
        large_image=large_image,
        large_text=large_text,
        small_image=small_image,
        small_text=small_text,
        start=start_ts,
        end=end_ts,
        buttons=buttons,
        status_display_type=cfg.status_display_type,
        lyric_line=current_lyric,
    )


def states_equivalent(a: RpcState | None, b: RpcState | None) -> bool:
    """Compares RPC states while allowing small timestamp drift (<= 2s)."""
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if (
        a.details != b.details
        or a.state != b.state
        or a.large_image != b.large_image
        or a.large_text != b.large_text
        or a.small_image != b.small_image
        or a.buttons != b.buttons
        or a.status_display_type != b.status_display_type
    ):
        return False

    if (a.start is None) != (b.start is None) or (a.end is None) != (b.end is None):
        return False
    if a.start is not None and b.start is not None and abs(a.start - b.start) > 2:
        return False
    if a.end is not None and b.end is not None and abs(a.end - b.end) > 2:
        return False
    return True


class DiscordRpcManager:
    """Manages Discord Rich Presence connection, reconnects, and rate-limited updates."""

    def __init__(
        self,
        client_id: str,
        min_update_interval: float = 4.0,
        activity_type: str = "listening",
        language: str = "ru",
    ) -> None:
        self.client_id = client_id
        self.min_update_interval = min_update_interval
        self.activity_type = activity_type
        self.language = language
        self._rpc: Presence | None = None
        self.connected: bool = False
        self.last_error: str | None = None
        self.last_sent_state: RpcState | None = None
        self.last_sent_at: float = 0.0
        self.update_count: int = 0
        self.last_app_name: str | None = None
        self._next_reconnect_at: float = 0.0

    def connect(self, now_mono: float | None = None) -> bool:
        now = time.monotonic() if now_mono is None else now_mono
        if self.connected:
            return True
        if now < self._next_reconnect_at:
            return False

        try:
            rpc = Presence(self.client_id)
            rpc.connect()
            self._rpc = rpc
            self.connected = True
            self.last_error = None
            return True
        except (DiscordNotFound, InvalidPipe, PipeClosed, ConnectionError, OSError) as exc:
            self.last_error = t(self.language, "rpc_err_not_found", exc=exc)
        except PyPresenceException as exc:
            self.last_error = t(self.language, "rpc_err_generic", exc=exc)
        except Exception as exc:
            self.last_error = t(self.language, "rpc_err_connect", exc=exc)

        self.connected = False
        self._rpc = None
        self._next_reconnect_at = now + 5.0
        return False

    def close(self) -> None:
        if self._rpc is not None:
            try:
                self._rpc.clear()
            except Exception:
                pass
            try:
                self._rpc.close()
            except Exception:
                pass
        self._rpc = None
        self.connected = False

    def clear(self) -> None:
        if self.last_sent_state is None:
            return
        if not self.connected or self._rpc is None:
            self.last_sent_state = None
            return
        try:
            self._rpc.clear()
            self.last_sent_state = None
            self.last_sent_at = time.monotonic()
            self.last_error = None
        except Exception as exc:
            self._handle_disconnect(exc)

    def should_send(self, new_state: RpcState, force: bool = False, now_mono: float | None = None) -> bool:
        if states_equivalent(self.last_sent_state, new_state):
            return False
        if force or self.last_sent_state is None:
            return True
        now = time.monotonic() if now_mono is None else now_mono
        return (now - self.last_sent_at) >= self.min_update_interval

    def update(self, state: RpcState | None, force: bool = False) -> bool:
        if state is None:
            self.clear()
            return False

        if not self.connect():
            return False

        now = time.monotonic()
        if not self.should_send(state, force=force, now_mono=now):
            return False

        kwargs: dict[str, Any] = {
            "activity_type": _ACTIVITY_MAP.get(self.activity_type, ActivityType.LISTENING),
            "status_display_type": _STATUS_MAP.get(state.status_display_type, StatusDisplayType.DETAILS),
            "details": state.details,
            "state": state.state,
            "instance": False,
        }
        if state.large_image:
            kwargs["large_image"] = state.large_image
        if state.large_text:
            kwargs["large_text"] = state.large_text
        if state.small_image:
            kwargs["small_image"] = state.small_image
        if state.small_text:
            kwargs["small_text"] = state.small_text
        if state.start is not None:
            kwargs["start"] = state.start
        if state.end is not None:
            kwargs["end"] = state.end
        if state.buttons:
            kwargs["buttons"] = state.buttons

        try:
            assert self._rpc is not None
            response = self._rpc.update(**kwargs)
            if isinstance(response, dict):
                data = response.get("data")
                if isinstance(data, dict) and data.get("name"):
                    self.last_app_name = str(data["name"])
            self.last_sent_state = state
            self.last_sent_at = now
            self.update_count += 1
            self.last_error = None
            return True
        except Exception as exc:
            self._handle_disconnect(exc)
            return False

    def _handle_disconnect(self, exc: Exception) -> None:
        self.last_error = t(self.language, "rpc_err_lost", exc=exc)
        self.connected = False
        if self._rpc is not None:
            try:
                self._rpc.close()
            except Exception:
                pass
        self._rpc = None
        self._next_reconnect_at = time.monotonic() + 5.0
