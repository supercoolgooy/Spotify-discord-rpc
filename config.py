from __future__ import annotations

from dataclasses import asdict, dataclass, fields
import json
import os
from pathlib import Path

from i18n import normalize_lang

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config.json"


@dataclass(slots=True)
class AppConfig:
    discord_client_id: str = ""
    language: str = "ru"  # "ru" | "en"
    source: str = "auto"  # "auto" | "smtc" | "spotify_api"
    poll_interval: float = 0.25
    min_rpc_update_interval: float = 4.0
    display_mode: str = "stacked_lyrics"  # "stacked_lyrics" | "title_and_lyric" | "lyric_and_track"
    activity_type: str = "listening"  # "listening" | "playing"
    status_display_type: str = "details"  # "name" | "state" | "details"
    lyric_prefix: str = "♪ "
    lyric_separator: str = " / "
    auto_group_lyrics: bool = True
    max_grouped_lines: int = 2  # stacked_lyrics caps at 2 clean rows; 0 = unlimited for single-row modes
    lyric_offset_ms: int = 0
    rpc_lead_ms: int = 200
    show_progress_bar: bool = True
    show_paused: bool = True
    show_spotify_button: bool = True
    button_label: str = "Слушать в Spotify"
    fetch_artwork: bool = True
    cache_lyrics: bool = True
    default_large_image: str = ""
    small_image_playing: str = ""
    small_image_paused: str = ""
    spotify_client_id: str = ""
    spotify_client_secret: str = ""
    spotify_redirect_uri: str = "http://127.0.0.1:8888/callback"
    console_ui: bool = True

    def validate(self) -> None:
        self.discord_client_id = str(self.discord_client_id).strip()
        self.language = normalize_lang(self.language)
        self.source = str(self.source).strip().lower()
        if self.source not in {"auto", "smtc", "spotify_api"}:
            self.source = "auto"

        self.display_mode = str(self.display_mode).strip().lower()
        if self.display_mode not in {"stacked_lyrics", "title_and_lyric", "lyric_and_track"}:
            self.display_mode = "stacked_lyrics"

        self.activity_type = str(self.activity_type).strip().lower()
        if self.activity_type not in {"listening", "playing"}:
            self.activity_type = "listening"

        self.status_display_type = str(self.status_display_type).strip().lower()
        if self.status_display_type not in {"name", "state", "details"}:
            self.status_display_type = "details"

        self.poll_interval = max(0.1, min(5.0, float(self.poll_interval)))
        self.min_rpc_update_interval = max(1.0, min(60.0, float(self.min_rpc_update_interval)))
        self.lyric_offset_ms = int(self.lyric_offset_ms)
        self.rpc_lead_ms = max(0, min(2000, int(self.rpc_lead_ms)))
        self.max_grouped_lines = max(0, min(10, int(self.max_grouped_lines)))
        self.auto_group_lyrics = bool(self.auto_group_lyrics)
        self.lyric_separator = str(self.lyric_separator) if self.lyric_separator is not None else " / "
        if not self.lyric_separator:
            self.lyric_separator = " / "
        self.button_label = str(self.button_label).strip()[:32] or "Слушать в Spotify"


def load_config(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    data: dict[str, object] = {}
    if path.exists():
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            valid_keys = {f.name for f in fields(AppConfig)}
            data = {k: v for k, v in raw.items() if k in valid_keys}

    cfg = AppConfig(**data)  # type: ignore[arg-type]

    env_discord_id = os.environ.get("DISCORD_CLIENT_ID")
    if env_discord_id:
        cfg.discord_client_id = env_discord_id

    env_sp_id = os.environ.get("SPOTIFY_CLIENT_ID")
    if env_sp_id:
        cfg.spotify_client_id = env_sp_id

    env_sp_secret = os.environ.get("SPOTIFY_CLIENT_SECRET")
    if env_sp_secret:
        cfg.spotify_client_secret = env_sp_secret

    cfg.validate()
    return cfg


def save_config(cfg: AppConfig, path: Path = DEFAULT_CONFIG_PATH) -> None:
    cfg.validate()
    path.write_text(json.dumps(asdict(cfg), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def reset_discord_client_id(path: Path = DEFAULT_CONFIG_PATH) -> AppConfig:
    """Clears discord_client_id in config.json while preserving other settings."""
    cfg = load_config(path)
    cfg.discord_client_id = ""
    save_config(cfg, path)
    return cfg
