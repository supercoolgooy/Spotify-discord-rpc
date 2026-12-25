from __future__ import annotations

import argparse
from concurrent.futures import Future, ThreadPoolExecutor
import os
import sys
import time

from artwork import ArtworkClient
from config import DEFAULT_CONFIG_PATH, AppConfig, load_config, reset_discord_client_id, save_config
from discord_rpc import DiscordRpcManager, build_rpc_state
from i18n import normalize_lang, t
from lyrics import LyricsClient, get_current_lyric, get_lyric_group
from models import LyricGroup, LyricsResult, TrackInfo
from spotify_source import create_spotify_source


def _enable_utf8_console() -> None:
    if sys.platform == "win32":
        os.system("")  # Enables ANSI escape codes in Windows Terminal / cmd
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


def format_ms(ms: int) -> str:
    total_s = max(0, ms // 1000)
    minutes, seconds = divmod(total_s, 60)
    return f"{minutes:02d}:{seconds:02d}"


def build_progress_bar(position_ms: int, duration_ms: int, width: int = 28) -> str:
    if duration_ms <= 0:
        return "─" * width
    ratio = max(0.0, min(1.0, position_ms / duration_ms))
    filled = int(round(ratio * width))
    return "█" * filled + "░" * (width - filled)


def ensure_discord_client_id(cfg: AppConfig) -> bool:
    if cfg.discord_client_id and cfg.discord_client_id.isdigit():
        return True

    lang = cfg.language
    print("=" * 64)
    print(f"  {t(lang, 'app_title')}")
    print("=" * 64)
    print(f"\n{t(lang, 'setup_intro')}")
    print(t(lang, "setup_step_1"))
    print(t(lang, "setup_step_2"))
    print(t(lang, "setup_step_2_hint"))
    print(t(lang, "setup_step_3"))
    print(t(lang, "setup_step_4", path=DEFAULT_CONFIG_PATH))

    if not sys.stdin.isatty():
        print(t(lang, "setup_non_tty"))
        return False

    try:
        entered = input(t(lang, "setup_prompt")).strip()
    except (EOFError, KeyboardInterrupt):
        return False

    if not entered or not entered.isdigit():
        print(t(lang, "setup_invalid_id"))
        return False

    cfg.discord_client_id = entered
    save_config(cfg, DEFAULT_CONFIG_PATH)
    print(t(lang, "setup_saved", path=DEFAULT_CONFIG_PATH))
    return True


def render_dashboard(
    lang: str,
    source_name: str,
    track: TrackInfo | None,
    position_ms: int,
    lyrics: LyricsResult,
    current_lyric: str | None,
    next_lyric: str | None,
    rpc_connected: bool,
    rpc_app_name: str | None,
    rpc_updates: int,
    rpc_sent_text: str | None,
    rpc_group_count: int,
    rpc_error: str | None,
    fetching: bool,
) -> None:
    rpc_status = t(lang, "dash_rpc_disconnected")
    if rpc_connected:
        app_info = f" | app: {rpc_app_name}" if rpc_app_name else ""
        rpc_status = t(lang, "dash_rpc_connected", app_info=app_info, updates=rpc_updates)

    lines = [
        "\x1b[2J\x1b[H",
        "╔══════════════════════════════════════════════════════════════╗",
        f"║         {t(lang, 'dash_header'):^50}   ║",
        "╚══════════════════════════════════════════════════════════════╝",
        f"  {t(lang, 'dash_source'):<15}: {source_name}",
        f"  {t(lang, 'dash_rpc'):<15}: {rpc_status}",
    ]
    if rpc_app_name and rpc_app_name.strip().lower() == "spotify":
        lines.append(t(lang, "dash_spotify_name_warn"))
    if rpc_error:
        lines.append(t(lang, "dash_rpc_error", error=rpc_error))
    lines.append("")

    if track is None:
        lines.append(t(lang, "dash_nothing_playing"))
        lines.append(t(lang, "dash_play_hint"))
    else:
        status_icon = "▶" if track.is_playing else "⏸"
        lines.append(f"  {status_icon} {t(lang, 'dash_track'):<13}: {track.title}")
        lines.append(f"    {t(lang, 'dash_artist'):<13}: {track.artist or '—'}")
        if track.album:
            lines.append(f"    {t(lang, 'dash_album'):<13}: {track.album}")
        bar = build_progress_bar(position_ms, track.duration_ms)
        lines.append(f"    {t(lang, 'dash_progress'):<13}: {format_ms(position_ms)} [{bar}] {format_ms(track.duration_ms)}")
        lines.append("")
        if fetching:
            lines.append(f"  {t(lang, 'dash_lyrics'):<15}: {t(lang, 'dash_loading')}")
        elif lyrics.is_synced:
            lines.append(f"  ♪ {t(lang, 'dash_now'):<13}: {current_lyric or t(lang, 'dash_waiting')}")
            if next_lyric:
                lines.append(f"    {t(lang, 'dash_next'):<13}: {next_lyric}")
            lines.append(f"    {t(lang, 'dash_lyrics_source'):<13}: {lyrics.source}")
        elif lyrics.is_instrumental:
            lines.append(f"  {t(lang, 'dash_instrumental')}")
        else:
            lines.append(f"  {t(lang, 'dash_lyrics'):<15}: {t(lang, 'dash_no_synced')}")

        if rpc_sent_text:
            lines.append("")
            batch_hint = t(lang, "dash_lines_badge", count=rpc_group_count) if rpc_group_count > 1 else ""
            lines.append(f"  {t(lang, 'dash_in_discord'):<15}: {rpc_sent_text}{batch_hint}")

    lines.append("")
    lines.append(t(lang, "dash_footer"))
    print("\n".join(lines), flush=True)


def run_rpc_test(cfg: AppConfig, seconds: int = 30) -> int:
    if not ensure_discord_client_id(cfg):
        return 1

    lang = cfg.language
    mgr = DiscordRpcManager(cfg.discord_client_id, cfg.min_rpc_update_interval, cfg.activity_type, lang)
    print(t(lang, "test_connecting", client_id=cfg.discord_client_id))
    if not mgr.connect():
        print(t(lang, "test_connect_err", error=mgr.last_error))
        return 1

    test_track = TrackInfo(
        title=t(lang, "test_track_title"),
        artist=t(lang, "test_track_artist"),
        album="Discord RPC",
        duration_ms=180000,
        position_ms=30000,
        is_playing=True,
    )
    test_lyric = t(lang, "test_lyric")
    state = build_rpc_state(
        test_track,
        LyricsResult(is_synced=True),
        test_lyric,
        None,
        cfg,
        lyric_lines=(test_lyric,),
    )
    ok = mgr.update(state, force=True)
    status_label = t(lang, "test_status_ok") if ok else t(lang, "test_status_err")
    print(t(lang, "test_result", status=status_label, app=mgr.last_app_name, activity_type=cfg.activity_type))
    if mgr.last_error:
        print(t(lang, "test_error", error=mgr.last_error))
    print(t(lang, "test_wait", seconds=seconds))
    try:
        time.sleep(seconds)
    except KeyboardInterrupt:
        pass
    finally:
        mgr.close()
    return 0 if ok else 1


def run_reset_id(lang: str) -> int:
    reset_discord_client_id(DEFAULT_CONFIG_PATH)
    print(t(lang, "reset_done", path=DEFAULT_CONFIG_PATH))
    if os.environ.get("DISCORD_CLIENT_ID"):
        print(t(lang, "reset_env_note"))
    return 0


def run_app(cfg: AppConfig, dry_run: bool = False) -> int:
    lang = cfg.language
    if not dry_run and not ensure_discord_client_id(cfg):
        return 1

    if not DEFAULT_CONFIG_PATH.exists() and not dry_run:
        save_config(cfg, DEFAULT_CONFIG_PATH)

    try:
        spotify = create_spotify_source(cfg)
    except Exception as exc:
        print(t(lang, "source_init_err", exc=exc))
        return 1

    lyrics_client = LyricsClient(use_disk_cache=cfg.cache_lyrics)
    artwork_client = ArtworkClient()
    rpc = (
        None
        if dry_run
        else DiscordRpcManager(cfg.discord_client_id, cfg.min_rpc_update_interval, cfg.activity_type, lang)
    )

    current_track_key: str | None = None
    last_is_playing: bool | None = None
    current_lyrics = LyricsResult()
    current_artwork: str | None = None
    active_group: LyricGroup | None = None
    last_effective_pos: int | None = None
    pending_fetch: tuple[str, Future[tuple[LyricsResult, str | None]]] | None = None

    last_log_line = ""
    last_render_at = 0.0

    def fetch_metadata(track: TrackInfo) -> tuple[LyricsResult, str | None]:
        fetched_lyrics = lyrics_client.fetch(track)
        fetched_art = artwork_client.fetch(track) if cfg.fetch_artwork else track.artwork_url
        return fetched_lyrics, fetched_art

    print(t(lang, "starting", source=spotify.name))
    with ThreadPoolExecutor(max_workers=2) as executor:
        try:
            while True:
                loop_start = time.monotonic()
                try:
                    track = spotify.get_current_track()
                except Exception as exc:
                    track = None
                    if not cfg.console_ui:
                        print(t(lang, "spotify_read_err", exc=exc))

                if track is None:
                    if current_track_key is not None:
                        current_track_key = None
                        last_is_playing = None
                        current_lyrics = LyricsResult()
                        current_artwork = None
                        active_group = None
                        last_effective_pos = None
                        pending_fetch = None
                    if rpc is not None:
                        rpc.clear()
                    if cfg.console_ui and (loop_start - last_render_at) >= 1.0:
                        render_dashboard(
                            lang=lang,
                            source_name=spotify.name,
                            track=None,
                            position_ms=0,
                            lyrics=current_lyrics,
                            current_lyric=None,
                            next_lyric=None,
                            rpc_connected=bool(rpc and rpc.connected),
                            rpc_app_name=rpc.last_app_name if rpc else None,
                            rpc_updates=rpc.update_count if rpc else 0,
                            rpc_sent_text=None,
                            rpc_group_count=0,
                            rpc_error=rpc.last_error if rpc else None,
                            fetching=False,
                        )
                        last_render_at = loop_start
                    time.sleep(cfg.poll_interval)
                    continue

                track_changed = track.track_key != current_track_key
                playback_toggled = last_is_playing is not None and track.is_playing != last_is_playing
                force_rpc = track_changed or playback_toggled

                if track_changed:
                    current_track_key = track.track_key
                    current_lyrics = LyricsResult()
                    current_artwork = track.artwork_url
                    active_group = None
                    last_effective_pos = None
                    pending_fetch = (track.track_key, executor.submit(fetch_metadata, track))

                last_is_playing = track.is_playing

                fetching = False
                if pending_fetch is not None:
                    fetch_key, future = pending_fetch
                    if future.done():
                        if fetch_key == current_track_key:
                            try:
                                current_lyrics, current_artwork = future.result()
                                active_group = None
                                force_rpc = True
                            except Exception:
                                pass
                        pending_fetch = None
                    else:
                        fetching = True

                pos_ms = track.estimated_position_ms()
                current_lyric, next_lyric = get_current_lyric(
                    current_lyrics, pos_ms, offset_ms=cfg.lyric_offset_ms
                )
                effective_pos = max(0, pos_ms + cfg.lyric_offset_ms + cfg.rpc_lead_ms)

                seek_detected = False
                if current_lyrics.is_synced and last_effective_pos is not None:
                    if abs(effective_pos - last_effective_pos) > 2500:
                        seek_detected = True
                if active_group is not None:
                    if effective_pos < active_group.start_time_ms - 500:
                        seek_detected = True
                    elif active_group.next_time_ms is not None and effective_pos > active_group.next_time_ms + 2000:
                        seek_detected = True
                last_effective_pos = effective_pos

                rpc_lyric_text = current_lyric
                rpc_lyric_lines: tuple[str, ...] | None = (current_lyric,) if current_lyric else None
                candidate_group: LyricGroup | None = None
                window_ms = int(cfg.min_rpc_update_interval * 1000)

                if track.is_playing and current_lyrics.is_synced:
                    need_new_group = (
                        active_group is None
                        or seek_detected
                        or (active_group.next_time_ms is not None and effective_pos >= active_group.next_time_ms)
                    )
                    if need_new_group:
                        is_stacked = cfg.display_mode == "stacked_lyrics"
                        effective_max_lines = (
                            (min(cfg.max_grouped_lines, 2) if cfg.max_grouped_lines > 0 else 2)
                            if is_stacked
                            else cfg.max_grouped_lines
                        )
                        candidate_group = get_lyric_group(
                            lyrics=current_lyrics,
                            position_ms=pos_ms,
                            window_ms=window_ms,
                            offset_ms=cfg.lyric_offset_ms,
                            lead_ms=cfg.rpc_lead_ms,
                            prefix=cfg.lyric_prefix,
                            separator=cfg.lyric_separator,
                            max_lines=effective_max_lines,
                            enabled=cfg.auto_group_lyrics,
                            stacked=is_stacked,
                        )
                        if candidate_group is not None:
                            rpc_lyric_text = candidate_group.text
                            rpc_lyric_lines = candidate_group.lines
                        elif seek_detected:
                            active_group = None
                            rpc_lyric_text = None
                            rpc_lyric_lines = None
                    elif active_group is not None:
                        rpc_lyric_text = active_group.text
                        rpc_lyric_lines = active_group.lines
                elif not current_lyrics.is_synced:
                    active_group = None

                rpc_state = build_rpc_state(
                    track=track,
                    lyrics=current_lyrics,
                    current_lyric=rpc_lyric_text,
                    artwork_url=current_artwork,
                    cfg=cfg,
                    lyric_lines=rpc_lyric_lines,
                )

                if rpc is not None:
                    sent = rpc.update(rpc_state, force=force_rpc)
                    if sent and candidate_group is not None:
                        active_group = candidate_group
                    elif sent and rpc_lyric_text is None:
                        active_group = None
                elif dry_run and candidate_group is not None:
                    active_group = candidate_group

                rpc_sent_text = None
                if rpc is not None and rpc.last_sent_state is not None:
                    parts = [rpc.last_sent_state.details, rpc.last_sent_state.state]
                    if cfg.display_mode == "stacked_lyrics" and rpc.last_sent_state.large_text:
                        parts.append(rpc.last_sent_state.large_text)
                    rpc_sent_text = " | ".join(parts)
                elif dry_run and rpc_state is not None:
                    parts = [rpc_state.details, rpc_state.state]
                    if cfg.display_mode == "stacked_lyrics" and rpc_state.large_text:
                        parts.append(rpc_state.large_text)
                    rpc_sent_text = f"[dry-run] {' | '.join(parts)}"

                if cfg.console_ui:
                    if (loop_start - last_render_at) >= 0.45 or track_changed or playback_toggled:
                        render_dashboard(
                            lang=lang,
                            source_name=spotify.name,
                            track=track,
                            position_ms=pos_ms,
                            lyrics=current_lyrics,
                            current_lyric=current_lyric,
                            next_lyric=next_lyric,
                            rpc_connected=bool(rpc and rpc.connected),
                            rpc_app_name=rpc.last_app_name if rpc else None,
                            rpc_updates=rpc.update_count if rpc else 0,
                            rpc_sent_text=rpc_sent_text,
                            rpc_group_count=active_group.line_count if active_group else 0,
                            rpc_error=rpc.last_error if rpc else None,
                            fetching=fetching,
                        )
                        last_render_at = loop_start
                else:
                    summary = f"{track.artist} - {track.title} | {rpc_lyric_text or '-'}"
                    if summary != last_log_line:
                        print(f"[{format_ms(pos_ms)}] {summary}", flush=True)
                        last_log_line = summary

                elapsed = time.monotonic() - loop_start
                sleep_for = max(0.05, cfg.poll_interval - elapsed)
                # Wake up right on the next lyric batch boundary to minimize delay.
                if track.is_playing and current_lyrics.is_synced:
                    next_boundary_ms: int | None = None
                    if active_group is not None:
                        next_boundary_ms = active_group.next_time_ms
                    else:
                        first_line = next((line for line in current_lyrics.lines if line.text), None)
                        if first_line is not None and first_line.time_ms > effective_pos:
                            next_boundary_ms = first_line.time_ms
                    if next_boundary_ms is not None and next_boundary_ms > effective_pos:
                        wait_s = (next_boundary_ms - effective_pos) / 1000.0
                        sleep_for = min(sleep_for, max(0.02, wait_s))
                time.sleep(sleep_for)

        except KeyboardInterrupt:
            print(t(lang, "stopping"))
        finally:
            if rpc is not None:
                rpc.close()
            if hasattr(spotify, "close"):
                spotify.close()  # type: ignore[attr-defined]
    return 0


def _peek_lang(argv: list[str], default_lang: str) -> str:
    for idx, arg in enumerate(argv):
        if arg == "--lang" and idx + 1 < len(argv):
            return normalize_lang(argv[idx + 1])
        if arg.startswith("--lang="):
            return normalize_lang(arg.split("=", 1)[1])
    return normalize_lang(default_lang)


def parse_args(lang: str) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=t(lang, "cli_desc"))
    parser.add_argument("--dry-run", action="store_true", help=t(lang, "cli_dry_run"))
    parser.add_argument("--no-ui", action="store_true", help=t(lang, "cli_no_ui"))
    parser.add_argument("--source", choices=["auto", "smtc", "spotify_api"], help=t(lang, "cli_source"))
    parser.add_argument("--offset", type=int, help=t(lang, "cli_offset"))
    parser.add_argument("--activity-type", choices=["listening", "playing"], help=t(lang, "cli_activity_type"))
    parser.add_argument("--lang", choices=["ru", "en"], help=t(lang, "cli_lang"))
    parser.add_argument("--reset-id", action="store_true", help=t(lang, "cli_reset_id"))
    parser.add_argument("--test-rpc", action="store_true", help=t(lang, "cli_test_rpc"))
    return parser.parse_args()


def main() -> None:
    _enable_utf8_console()
    cfg = load_config(DEFAULT_CONFIG_PATH)
    help_lang = _peek_lang(sys.argv[1:], cfg.language)
    args = parse_args(help_lang)

    if args.lang:
        cfg.language = normalize_lang(args.lang)
    if args.reset_id:
        raise SystemExit(run_reset_id(cfg.language))
    if args.no_ui:
        cfg.console_ui = False
    if args.source:
        cfg.source = args.source
    if args.offset is not None:
        cfg.lyric_offset_ms = args.offset
    if args.activity_type:
        cfg.activity_type = args.activity_type

    if args.test_rpc:
        raise SystemExit(run_rpc_test(cfg))

    raise SystemExit(run_app(cfg, dry_run=args.dry_run))


if __name__ == "__main__":
    main()
