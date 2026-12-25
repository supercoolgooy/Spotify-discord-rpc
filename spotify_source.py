from __future__ import annotations

import asyncio
import base64
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
from pathlib import Path
import secrets
import sys
import threading
import time
from typing import Protocol
from urllib.parse import parse_qs, quote_plus, urlencode, urlparse
import webbrowser

import requests

from config import BASE_DIR, AppConfig
from i18n import t
from models import TrackInfo

TOKEN_CACHE_PATH = BASE_DIR / ".spotify_token.json"


def _build_spotify_search_url(artist: str, title: str) -> str:
    query = quote_plus(f"{artist} {title}".strip())
    return f"https://open.spotify.com/search/{query}"


def _parse_spotify_artist_album(artist: str, album: str) -> tuple[str, str]:
    clean_artist = artist.strip()
    clean_album = album.strip()
    if not clean_album:
        for sep in (" — ", " – "):
            if sep in clean_artist:
                left, right = clean_artist.split(sep, 1)
                if left.strip() and right.strip():
                    return left.strip(), right.strip()
    return clean_artist, clean_album


class SpotifySource(Protocol):
    name: str

    def get_current_track(self) -> TrackInfo | None:
        ...


class SmtcSpotifySource:
    """Reads currently playing Spotify track via Windows SMTC (zero-config)."""

    name = "Windows SMTC"

    def __init__(self, language: str = "ru") -> None:
        if sys.platform != "win32":
            raise RuntimeError(t(language, "smtc_windows_only"))

        from winrt.windows.media.control import (
            GlobalSystemMediaTransportControlsSessionManager as MediaManager,
            GlobalSystemMediaTransportControlsSessionPlaybackStatus as PlaybackStatus,
        )

        self._media_manager_cls = MediaManager
        self._playing_status = PlaybackStatus.PLAYING
        self._paused_status = PlaybackStatus.PAUSED
        self._stopped_status = PlaybackStatus.STOPPED
        self._manager = None
        self._loop = asyncio.new_event_loop()

        # Continuity tracking so lyrics don't stutter between coarse SMTC ticks.
        self._last_track_key: str | None = None
        self._last_raw_pos_ms: int | None = None
        self._last_updated_iso: str | None = None
        self._anchor_pos_ms: int = 0
        self._anchor_mono: float = 0.0
        self._last_is_playing: bool = False

    def close(self) -> None:
        if not self._loop.is_closed():
            self._loop.close()

    def get_current_track(self) -> TrackInfo | None:
        return self._loop.run_until_complete(self._get_current_track_async())

    async def _ensure_manager(self):
        if self._manager is None:
            self._manager = await self._media_manager_cls.request_async()
        return self._manager

    async def _find_spotify_session(self):
        manager = await self._ensure_manager()
        try:
            sessions = manager.get_sessions()
        except Exception:
            self._manager = None
            manager = await self._ensure_manager()
            sessions = manager.get_sessions()

        spotify_sessions = []
        for session in sessions:
            try:
                app_id = (session.source_app_user_model_id or "").lower()
            except Exception:
                continue
            if "spotify" in app_id:
                spotify_sessions.append(session)

        if not spotify_sessions:
            return None

        # Prefer an actively playing Spotify session if multiple exist.
        for session in spotify_sessions:
            try:
                playback = session.get_playback_info()
                if playback and playback.playback_status == self._playing_status:
                    return session
            except Exception:
                continue
        return spotify_sessions[0]

    def _compute_position_ms(
        self,
        track_key: str,
        raw_pos_ms: int,
        duration_ms: int,
        is_playing: bool,
        last_updated: datetime | None,
        now_mono: float,
    ) -> tuple[int, float]:
        updated_iso = last_updated.isoformat() if last_updated is not None else ""
        now_utc = datetime.now(timezone.utc)

        # Compute SMTC-reported extrapolated position.
        reported_pos_ms = raw_pos_ms
        if is_playing and last_updated is not None and last_updated.year >= 2000:
            if last_updated.tzinfo is None:
                last_updated = last_updated.replace(tzinfo=timezone.utc)
            age_ms = int((now_utc - last_updated).total_seconds() * 1000)
            if 0 <= age_ms <= max(duration_ms, 600_000):
                reported_pos_ms = raw_pos_ms + age_ms

        if duration_ms > 0:
            reported_pos_ms = max(0, min(reported_pos_ms, duration_ms))
        else:
            reported_pos_ms = max(0, reported_pos_ms)

        same_track = track_key == self._last_track_key
        same_raw_tick = (
            raw_pos_ms == self._last_raw_pos_ms and updated_iso == self._last_updated_iso
        )

        if same_track and is_playing and self._last_is_playing:
            est_pos = self._anchor_pos_ms + int((now_mono - self._anchor_mono) * 1000)
            if duration_ms > 0:
                est_pos = min(est_pos, duration_ms)
            # Keep smooth local clock if Spotify didn't send a new tick or the jump is tiny.
            if same_raw_tick or abs(reported_pos_ms - est_pos) < 1500:
                return est_pos, now_mono

        # Resync anchor on track change, play/pause transition, or seek.
        self._last_track_key = track_key
        self._last_raw_pos_ms = raw_pos_ms
        self._last_updated_iso = updated_iso
        self._anchor_pos_ms = reported_pos_ms
        self._anchor_mono = now_mono
        self._last_is_playing = is_playing
        return reported_pos_ms, now_mono

    async def _get_current_track_async(self) -> TrackInfo | None:
        session = await self._find_spotify_session()
        if session is None:
            self._last_track_key = None
            return None

        playback = session.get_playback_info()
        if playback is None:
            return None

        status = playback.playback_status
        is_playing = status == self._playing_status
        is_paused = status == self._paused_status
        if not is_playing and not is_paused:
            self._last_track_key = None
            return None

        info = await session.try_get_media_properties_async()
        if info is None:
            return None

        title = (info.title or "").strip()
        if not title:
            return None

        artist, album = _parse_spotify_artist_album(info.artist or "", info.album_title or "")
        if not artist:
            artist = (info.album_artist or "").strip()

        timeline = session.get_timeline_properties()
        duration_ms = 0
        raw_pos_ms = 0
        last_updated: datetime | None = None
        if timeline is not None:
            start_td = timeline.start_time
            end_td = timeline.end_time
            pos_td = timeline.position
            if end_td is not None and start_td is not None:
                duration_ms = max(0, int((end_td - start_td).total_seconds() * 1000))
            if pos_td is not None and start_td is not None:
                raw_pos_ms = max(0, int((pos_td - start_td).total_seconds() * 1000))
            try:
                last_updated = timeline.last_updated_time
            except Exception:
                last_updated = None

        now_mono = time.monotonic()
        track_key = f"{artist.lower()}::{title.lower()}"
        pos_ms, sampled_at = self._compute_position_ms(
            track_key=track_key,
            raw_pos_ms=raw_pos_ms,
            duration_ms=duration_ms,
            is_playing=is_playing,
            last_updated=last_updated,
            now_mono=now_mono,
        )

        # Keep continuity anchor in sync with returned position.
        self._anchor_pos_ms = pos_ms
        self._anchor_mono = sampled_at
        self._last_is_playing = is_playing

        return TrackInfo(
            title=title,
            artist=artist,
            album=album,
            duration_ms=duration_ms,
            position_ms=pos_ms,
            is_playing=is_playing,
            sampled_at=sampled_at,
            track_url=_build_spotify_search_url(artist, title),
            artwork_url=None,
            source="smtc",
        )


class SpotifyApiSource:
    """Optional Spotify Web API reader with OAuth Authorization Code flow."""

    name = "Spotify Web API"
    AUTH_URL = "https://accounts.spotify.com/authorize"
    TOKEN_URL = "https://accounts.spotify.com/api/token"
    CURRENTLY_PLAYING_URL = "https://api.spotify.com/v1/me/player/currently-playing"
    SCOPES = "user-read-currently-playing user-read-playback-state"

    def __init__(
        self,
        client_id: str,
        client_secret: str,
        redirect_uri: str,
        token_path: Path = TOKEN_CACHE_PATH,
        language: str = "ru",
    ) -> None:
        self.client_id = client_id.strip()
        self.client_secret = client_secret.strip()
        self.redirect_uri = redirect_uri.strip()
        self.token_path = token_path
        self.language = language
        self.session = requests.Session()
        self._access_token: str = ""
        self._refresh_token: str = ""
        self._expires_at: float = 0.0
        self._rate_limit_until: float = 0.0
        self._last_track: TrackInfo | None = None
        self._load_tokens()

    def _auth_headers(self) -> dict[str, str]:
        raw = f"{self.client_id}:{self.client_secret}".encode("utf-8")
        encoded = base64.b64encode(raw).decode("ascii")
        return {"Authorization": f"Basic {encoded}"}

    def _load_tokens(self) -> None:
        if not self.token_path.exists():
            return
        try:
            data = json.loads(self.token_path.read_text(encoding="utf-8"))
            self._access_token = str(data.get("access_token", ""))
            self._refresh_token = str(data.get("refresh_token", ""))
            self._expires_at = float(data.get("expires_at", 0.0))
        except Exception:
            pass

    def _save_tokens(self) -> None:
        payload = {
            "access_token": self._access_token,
            "refresh_token": self._refresh_token,
            "expires_at": self._expires_at,
        }
        self.token_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def _ensure_token(self) -> bool:
        now = time.time()
        if self._access_token and now < self._expires_at - 30:
            return True

        if self._refresh_token:
            resp = self.session.post(
                self.TOKEN_URL,
                headers=self._auth_headers(),
                data={"grant_type": "refresh_token", "refresh_token": self._refresh_token},
                timeout=10,
            )
            if resp.ok:
                data = resp.json()
                self._access_token = data["access_token"]
                self._refresh_token = data.get("refresh_token", self._refresh_token)
                self._expires_at = time.time() + float(data.get("expires_in", 3600))
                self._save_tokens()
                return True

        return self._authorize_interactive()

    def _authorize_interactive(self) -> bool:
        parsed = urlparse(self.redirect_uri)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 8888
        expected_path = parsed.path or "/callback"
        state = secrets.token_urlsafe(16)
        result: dict[str, str] = {}
        done_event = threading.Event()

        lang = self.language

        class CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                req_parsed = urlparse(self.path)
                if req_parsed.path != expected_path:
                    self.send_response(404)
                    self.end_headers()
                    return
                params = parse_qs(req_parsed.query)
                if params.get("state", [""])[0] != state:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b"Invalid OAuth state.")
                    return
                if "code" in params:
                    result["code"] = params["code"][0]
                elif "error" in params:
                    result["error"] = params["error"][0]
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(t(lang, "spotify_oauth_done").encode("utf-8"))
                done_event.set()

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                return

        server = HTTPServer((host, port), CallbackHandler)
        thread = threading.Thread(target=server.handle_request, daemon=True)
        thread.start()

        auth_url = f"{self.AUTH_URL}?{urlencode({'client_id': self.client_id, 'response_type': 'code', 'redirect_uri': self.redirect_uri, 'scope': self.SCOPES, 'state': state})}"
        print(t(self.language, "spotify_oauth_prompt"))
        print(auth_url)
        webbrowser.open(auth_url)

        done_event.wait(timeout=180)
        server.server_close()

        code = result.get("code")
        if not code:
            return False

        resp = self.session.post(
            self.TOKEN_URL,
            headers=self._auth_headers(),
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self.redirect_uri,
            },
            timeout=10,
        )
        if not resp.ok:
            return False

        data = resp.json()
        self._access_token = data["access_token"]
        self._refresh_token = data.get("refresh_token", "")
        self._expires_at = time.time() + float(data.get("expires_in", 3600))
        self._save_tokens()
        return True

    def get_current_track(self) -> TrackInfo | None:
        now = time.monotonic()
        if now < self._rate_limit_until:
            return self._last_track

        if not self._ensure_token():
            return None

        resp = self.session.get(
            self.CURRENTLY_PLAYING_URL,
            headers={"Authorization": f"Bearer {self._access_token}"},
            timeout=8,
        )
        if resp.status_code == 204:
            self._last_track = None
            return None
        if resp.status_code == 429:
            retry_after = float(resp.headers.get("Retry-After", "5"))
            self._rate_limit_until = time.monotonic() + retry_after
            return self._last_track
        if resp.status_code == 401:
            self._access_token = ""
            return self._last_track
        if not resp.ok:
            return self._last_track

        data = resp.json()
        item = data.get("item")
        if not isinstance(item, dict) or data.get("currently_playing_type") != "track":
            self._last_track = None
            return None

        artists = ", ".join(a.get("name", "") for a in item.get("artists", []) if a.get("name"))
        album_obj = item.get("album") or {}
        images = album_obj.get("images") or []
        artwork_url = images[0].get("url") if images else None
        external_urls = item.get("external_urls") or {}

        track = TrackInfo(
            title=str(item.get("name", "")).strip(),
            artist=artists.strip(),
            album=str(album_obj.get("name", "")).strip(),
            duration_ms=int(item.get("duration_ms") or 0),
            position_ms=int(data.get("progress_ms") or 0),
            is_playing=bool(data.get("is_playing")),
            sampled_at=time.monotonic(),
            track_url=external_urls.get("spotify"),
            artwork_url=artwork_url,
            source="spotify_api",
        )
        self._last_track = track
        return track


def create_spotify_source(cfg: AppConfig) -> SpotifySource:
    has_api_creds = bool(cfg.spotify_client_id and cfg.spotify_client_secret)
    if cfg.source == "spotify_api":
        if not has_api_creds:
            raise ValueError(t(cfg.language, "spotify_api_missing_creds"))
        return SpotifyApiSource(
            cfg.spotify_client_id,
            cfg.spotify_client_secret,
            cfg.spotify_redirect_uri,
            language=cfg.language,
        )
    if cfg.source == "auto" and has_api_creds:
        return SpotifyApiSource(
            cfg.spotify_client_id,
            cfg.spotify_client_secret,
            cfg.spotify_redirect_uri,
            language=cfg.language,
        )
    return SmtcSpotifySource(language=cfg.language)
