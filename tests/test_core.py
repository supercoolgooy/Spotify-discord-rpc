from __future__ import annotations

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from artwork import score_artwork_candidate
from config import AppConfig, load_config, reset_discord_client_id, save_config
from discord_rpc import DiscordRpcManager, build_rpc_state, clamp_discord_text, states_equivalent
from i18n import resolve_button_label, t
from lyrics import (
    LyricsClient,
    clean_title,
    get_current_lyric,
    get_lyric_group,
    is_word_by_word_lines,
    merge_word_by_word_lines,
    parse_lrc,
    primary_artist,
)
from models import LyricLine, LyricsResult, TrackInfo
from spotify_source import _parse_spotify_artist_album


class LyricsTests(unittest.TestCase):
    def test_parse_lrc_standard_and_multi_timestamp(self) -> None:
        raw = """
        [ar:Test Artist]
        [00:10.50]First line
        [00:20.00][01:00.250]Chorus line
        [00:15.2]Middle line
        """
        lines = parse_lrc(raw)
        self.assertEqual(
            lines,
            [
                LyricLine(10500, "First line"),
                LyricLine(15200, "Middle line"),
                LyricLine(20000, "Chorus line"),
                LyricLine(60250, "Chorus line"),
            ],
        )

    def test_parse_lrc_offset(self) -> None:
        raw = "[offset:+500]\n[00:05.00]Hello\n[00:00.20]Early"
        lines = parse_lrc(raw)
        self.assertEqual(lines, [LyricLine(0, "Early"), LyricLine(4500, "Hello")])

    def test_get_current_lyric_and_offset(self) -> None:
        lyrics = LyricsResult(
            lines=[
                LyricLine(5000, "Line 1"),
                LyricLine(10000, "Line 2"),
                LyricLine(15000, ""),
                LyricLine(20000, "Line 3"),
            ],
            is_synced=True,
            source="lrclib",
        )
        self.assertEqual(get_current_lyric(lyrics, 2000), (None, "Line 1"))
        self.assertEqual(get_current_lyric(lyrics, 5000), ("Line 1", "Line 2"))
        self.assertEqual(get_current_lyric(lyrics, 12000), ("Line 2", "Line 3"))
        self.assertEqual(get_current_lyric(lyrics, 16000), (None, "Line 3"))
        self.assertEqual(get_current_lyric(lyrics, 9500, offset_ms=600), ("Line 2", "Line 3"))
        self.assertEqual(get_current_lyric(lyrics, 25000), ("Line 3", None))

    def test_clean_title_and_primary_artist(self) -> None:
        self.assertEqual(clean_title("Bohemian Rhapsody - Remastered 2011"), "Bohemian Rhapsody")
        self.assertEqual(clean_title("Blinding Lights (feat. Rosalía)"), "Blinding Lights")
        self.assertEqual(clean_title("Numb (Deluxe Edition)"), "Numb")
        self.assertEqual(primary_artist("The Weeknd, Daft Punk"), "The Weeknd")
        self.assertEqual(primary_artist("Artist A & Artist B"), "Artist A")

    def test_get_lyric_group_packs_fast_lines_for_window(self) -> None:
        lyrics = LyricsResult(
            lines=[
                LyricLine(10000, "One"),
                LyricLine(11500, "Two"),
                LyricLine(13200, "Three"),
                LyricLine(15000, "Four"),
                LyricLine(21000, "Five"),
            ],
            is_synced=True,
            source="lrclib",
        )
        # Window 4s starting at 10.0s covers lines before 14.0s -> One / Two / Three.
        group = get_lyric_group(lyrics, position_ms=10000, window_ms=4000, prefix="♪ ", separator=" / ")
        assert group is not None
        self.assertEqual(group.text, "♪ One / Two / Three".removeprefix("♪ "))
        self.assertEqual(group.line_count, 3)
        self.assertEqual(group.next_time_ms, 15000)

        # Single long line starting at 15.0s -> next line is 21.0s (>= 19.0s), so only Four.
        group2 = get_lyric_group(lyrics, position_ms=15000, window_ms=4000, prefix="♪ ", separator=" / ")
        assert group2 is not None
        self.assertEqual(group2.text, "Four")
        self.assertEqual(group2.line_count, 1)
        self.assertEqual(group2.next_time_ms, 21000)

    def test_get_lyric_group_respects_char_and_line_limits(self) -> None:
        lyrics = LyricsResult(
            lines=[
                LyricLine(1000, "A" * 50),
                LyricLine(1500, "B" * 50),
                LyricLine(2000, "C" * 50),
                LyricLine(2500, "D" * 10),
            ],
            is_synced=True,
            source="lrclib",
        )
        group = get_lyric_group(lyrics, position_ms=1000, window_ms=5000, prefix="♪ ", separator=" / ", max_chars=128)
        assert group is not None
        self.assertEqual(group.line_count, 2)
        self.assertLessEqual(len("♪ " + group.text), 128)

        disabled = get_lyric_group(lyrics, position_ms=1000, window_ms=5000, enabled=False)
        assert disabled is not None
        self.assertEqual(disabled.line_count, 1)

    def test_word_by_word_detection_and_merging(self) -> None:
        raw = "\n".join(
            [
                "[00:15.79] You",
                "[00:16.24] know...",
                "[00:17.57] What",
                "[00:17.86] is",
                "[00:18.10] like",
                "[00:18.34] to",
                "[00:18.75] be",
                "[00:18.95] beautiful",
                "[00:23.15] I",
                "[00:23.64] know...",
                "[00:25.14] what",
                "[00:25.42] is",
                "[00:25.62] like",
            ]
        )
        lines = parse_lrc(raw)
        self.assertTrue(is_word_by_word_lines(lines))
        merged = merge_word_by_word_lines(lines)
        self.assertEqual(
            [line.text for line in merged],
            ["You know...", "What is like to be beautiful", "I know...", "what is like"],
        )

        # Normal line-by-line lyrics must not trigger word-by-word detection.
        normal = [LyricLine(i * 4000, f"This is a normal line {i}") for i in range(15)]
        self.assertFalse(is_word_by_word_lines(normal))

        # Search picker prefers line-by-line LRC over word-by-word LRC at matching duration.
        lc = LyricsClient(use_disk_cache=False)
        wbw_item = {"duration": 69.0, "syncedLyrics": raw, "plainLyrics": "x"}
        line_item = {
            "duration": 68.0,
            "syncedLyrics": "[00:15.65] You know what it's like to be beautiful\n[00:23.24] I know what it's like to be pitiful",
            "plainLyrics": "x",
        }
        chosen = lc._pick_best_search_match([wbw_item, line_item], target_duration_s=69.0)
        self.assertIs(chosen, line_item)

    def test_get_lyric_group_uses_current_pos_anchor_when_late(self) -> None:
        lyrics = LyricsResult(
            lines=[
                LyricLine(10000, "One"),
                LyricLine(13000, "Two"),
                LyricLine(15500, "Three"),
                LyricLine(17500, "Four"),
            ],
            is_synced=True,
            source="lrclib",
        )
        # Started sending at 12.5s -> cooldown ends at 16.5s, so include Two and Three!
        group = get_lyric_group(lyrics, position_ms=12500, window_ms=4000, lead_ms=0)
        assert group is not None
        self.assertEqual(group.text, "One / Two / Three")
        self.assertEqual(group.lines, ("One", "Two", "Three"))
        self.assertEqual(group.next_time_ms, 17500)

        # Stacked mode gives state & large_text their own 128-char rows, so 2 long lines fit cleanly
        # while a 3rd 80-char line would overflow row 3 (80 + 3 + 80 > 128).
        long_lyrics = LyricsResult(
            lines=[
                LyricLine(1000, "A" * 80),
                LyricLine(2000, "B" * 80),
                LyricLine(3000, "C" * 80),
            ],
            is_synced=True,
            source="lrclib",
        )
        stacked = get_lyric_group(long_lyrics, position_ms=1000, window_ms=4000, stacked=True, lead_ms=0)
        assert stacked is not None
        self.assertEqual(stacked.line_count, 2)


class SpotifyHelpersTests(unittest.TestCase):
    def test_parse_artist_album_em_dash(self) -> None:
        self.assertEqual(_parse_spotify_artist_album("Queen — A Night at the Opera", ""), ("Queen", "A Night at the Opera"))
        self.assertEqual(_parse_spotify_artist_album("Queen", "Innuendo"), ("Queen", "Innuendo"))

    def test_estimated_position_ms(self) -> None:
        playing = TrackInfo(title="T", artist="A", duration_ms=10000, position_ms=4000, is_playing=True, sampled_at=100.0)
        self.assertEqual(playing.estimated_position_ms(102.5), 6500)
        self.assertEqual(playing.estimated_position_ms(120.0), 10000)

        paused = TrackInfo(title="T", artist="A", duration_ms=10000, position_ms=4000, is_playing=False, sampled_at=100.0)
        self.assertEqual(paused.estimated_position_ms(110.0), 4000)


class DiscordRpcTests(unittest.TestCase):
    def test_clamp_discord_text(self) -> None:
        self.assertEqual(clamp_discord_text("A"), "A ")
        self.assertIsNone(clamp_discord_text("", ""))
        self.assertEqual(clamp_discord_text("", "Fallback"), "Fallback")
        long_text = "x" * 200
        clamped = clamp_discord_text(long_text)
        assert clamped is not None
        self.assertLessEqual(len(clamped), 128)
        self.assertTrue(clamped.endswith("..."))

    def test_build_rpc_state_modes_and_paused(self) -> None:
        track = TrackInfo(
            title="Song",
            artist="Artist",
            album="Album",
            duration_ms=180000,
            position_ms=30000,
            is_playing=True,
            track_url="https://open.spotify.com/search/Artist+Song",
        )
        lyrics = LyricsResult(is_synced=True)

        cfg = AppConfig(display_mode="title_and_lyric", lyric_prefix="♪ ")
        state = build_rpc_state(track, lyrics, "Current line", "https://img/cover.jpg", cfg)
        assert state is not None
        self.assertEqual(state.details, "Song")
        self.assertEqual(state.state, "♪ Current line")
        self.assertEqual(state.large_image, "https://img/cover.jpg")
        self.assertIsNotNone(state.start)
        self.assertIsNotNone(state.end)
        self.assertIsNotNone(state.buttons)

        cfg_swap = AppConfig(display_mode="lyric_and_track", lyric_prefix="> ")
        state_swap = build_rpc_state(track, lyrics, "Current line", None, cfg_swap)
        assert state_swap is not None
        self.assertEqual(state_swap.details, "> Current line")
        self.assertEqual(state_swap.state, "Artist - Song")

        cfg_stacked = AppConfig(display_mode="stacked_lyrics")
        s_one = build_rpc_state(track, lyrics, None, None, cfg_stacked, lyric_lines=("Only line",))
        assert s_one is not None
        self.assertEqual(s_one.details, "Artist - Song")
        self.assertEqual(s_one.state, "Only line")
        self.assertIsNone(s_one.large_text)

        s_two = build_rpc_state(
            track,
            lyrics,
            None,
            None,
            cfg_stacked,
            lyric_lines=("I want a goth babe in my life", "I want someone I can bite"),
        )
        assert s_two is not None
        self.assertEqual(s_two.details, "Artist - Song")
        self.assertEqual(s_two.state, "I want a goth babe in my life")
        self.assertEqual(s_two.large_text, "I want someone I can bite")

        s_three = build_rpc_state(
            track,
            lyrics,
            None,
            None,
            cfg_stacked,
            lyric_lines=("Line 1", "Line 2", "Line 3"),
        )
        assert s_three is not None
        self.assertEqual(s_three.details, "Artist - Song")
        self.assertEqual(s_three.state, "Line 1")
        self.assertEqual(s_three.large_text, "Line 2")

        s_four = build_rpc_state(
            track,
            lyrics,
            None,
            None,
            cfg_stacked,
            lyric_lines=("Line 1", "Line 2", "Line 3", "Line 4"),
        )
        assert s_four is not None
        self.assertEqual(s_four.state, "Line 1")
        self.assertEqual(s_four.large_text, "Line 2")

        paused_track = TrackInfo(title="Song", artist="Artist", is_playing=False)
        self.assertIsNone(build_rpc_state(paused_track, lyrics, None, None, AppConfig(show_paused=False)))
        paused_state = build_rpc_state(paused_track, lyrics, "Paused line", None, AppConfig(show_paused=True))
        assert paused_state is not None
        self.assertIn("Пауза", paused_state.state)

    def test_states_equivalent_and_rate_limit(self) -> None:
        track = TrackInfo(title="Song", artist="Artist", duration_ms=100000, position_ms=10000, is_playing=True)
        lyrics = LyricsResult(is_synced=True)
        cfg = AppConfig()
        s1 = build_rpc_state(track, lyrics, "Line 1", None, cfg)
        s2 = build_rpc_state(track, lyrics, "Line 1", None, cfg)
        s3 = build_rpc_state(track, lyrics, "Line 2", None, cfg)
        assert s1 and s2 and s3
        self.assertTrue(states_equivalent(s1, s2))

        mgr = DiscordRpcManager("123456", min_update_interval=4.0)
        self.assertTrue(mgr.should_send(s1, now_mono=10.0))
        mgr.last_sent_state = s1
        mgr.last_sent_at = 10.0

        self.assertFalse(mgr.should_send(s2, now_mono=20.0))
        self.assertFalse(mgr.should_send(s3, now_mono=12.0))
        self.assertTrue(mgr.should_send(s3, now_mono=14.0))
        self.assertTrue(mgr.should_send(s3, force=True, now_mono=11.0))


class ArtworkMatchingTests(unittest.TestCase):
    def test_rejects_unrelated_itunes_fallback(self) -> None:
        track = TrackInfo(title="i hait it", artist="overtonight, never goodbye", duration_ms=90000)
        self.assertIsNone(
            score_artwork_candidate(track, "Drops of Jupiter (Tell Me)", "Train", "Drops of Jupiter", 260000)
        )
        self.assertIsNone(
            score_artwork_candidate(track, "i dont like me either", "never goodbye", "i dont like me either", 60000)
        )

    def test_prefers_exact_match_over_wrong_track_and_variants(self) -> None:
        fbf = TrackInfo(title="Too Far Gone", artist="Fried By Fluoride", album="Fried By Fluoride")
        self.assertIsNone(score_artwork_candidate(fbf, "Long Gone", "Fried By Fluoride", "The Great Spirit"))
        exact = score_artwork_candidate(fbf, "Too Far Gone", "Fried By Fluoride", "Fried By Fluoride")
        self.assertIsNotNone(exact)

        hait = TrackInfo(title="i hait it", artist="overtonight, never goodbye", duration_ms=90000)
        orig = score_artwork_candidate(hait, "i hait it", "never goodbye", "i hait it", 90000)
        slowed = score_artwork_candidate(hait, "i hait it (slowed)", "never goodbye", "i hait it - slowed", 115000)
        sequel = score_artwork_candidate(hait, "i hait it 2", "never goodbye", "i hait it 2", 91000)
        assert orig is not None
        self.assertIsNone(slowed)
        self.assertIsNone(sequel)

        # Even without duration, original beats a remix/slowed variant.
        hait_no_dur = TrackInfo(title="i hait it", artist="overtonight, never goodbye")
        orig_no_dur = score_artwork_candidate(hait_no_dur, "i hait it", "never goodbye")
        slowed_no_dur = score_artwork_candidate(hait_no_dur, "i hait it (slowed)", "never goodbye")
        assert orig_no_dur is not None
        self.assertTrue(slowed_no_dur is None or orig_no_dur > slowed_no_dur)


class ConfigTests(unittest.TestCase):
    def test_save_load_and_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            cfg = AppConfig(
                discord_client_id="123456789",
                language="invalid",
                min_rpc_update_interval=0.1,
                source="invalid",
                activity_type="invalid",
            )
            save_config(cfg, path)
            with patch.dict(os.environ, {"DISCORD_CLIENT_ID": "999999"}):
                loaded = load_config(path)
            self.assertEqual(loaded.discord_client_id, "999999")
            self.assertEqual(loaded.language, "ru")
            self.assertEqual(loaded.min_rpc_update_interval, 1.0)
            self.assertEqual(loaded.source, "auto")
            self.assertEqual(loaded.activity_type, "listening")

            reset_cfg = reset_discord_client_id(path)
            self.assertEqual(reset_cfg.discord_client_id, "")
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop("DISCORD_CLIENT_ID", None)
                reloaded = load_config(path)
            self.assertEqual(reloaded.discord_client_id, "")

    def test_i18n_and_button_label_localization(self) -> None:
        self.assertEqual(resolve_button_label("Слушать в Spotify", "en"), "Listen on Spotify")
        self.assertEqual(resolve_button_label("Listen on Spotify", "ru"), "Слушать в Spotify")
        self.assertEqual(resolve_button_label("My Button", "en"), "My Button")
        self.assertIn("Paused", t("en", "rpc_paused"))
        self.assertIn("Пауза", t("ru", "rpc_paused"))


if __name__ == "__main__":
    unittest.main()
