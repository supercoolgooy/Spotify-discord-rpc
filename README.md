# Spotify Lyrics → Discord RPC

> **English** | [Русский](README.ru.md)

Displays your currently playing **Spotify** track in **Discord Rich Presence** (`Listening to ...`) together with **synced lyrics**, album artwork, and a live progress bar — with zero Spotify API setup required on Windows.

## Features

- **Zero-config Spotify tracking on Windows** via Windows SMTC (`winrt-Windows.Media.Control`) with smooth playback position extrapolation.
- **Synced lyrics via LRCLIB** with automatic title cleanup (`(Remastered)`, `(feat. ...)`), disk caching, and word-by-word karaoke LRC detection (automatically prefers line-by-line lyrics or merges phrases).
- **Stacked Discord layout (`stacked_lyrics`)**:
  - **Row 1 (bold):** `Artist - Title`
  - **Row 2 (regular):** Lyric line 1
  - **Row 3 (regular):** Lyric line 2 (same font weight as row 2 — no `/` separators)
- **Verified album artwork** from iTunes Search API and Deezer with strict candidate scoring (title, all artists, album, duration) to avoid mismatched covers or unwanted `slowed`/`remix`/sequel releases.
- **Smart rate-limit pacing** with lead time (`rpc_lead_ms`), seek detection, exact wake-up scheduling, and auto-reconnect.
- **Bilingual UI (`ru` / `en`)** via `--lang` or `config.json`.
- **Easy ID reset (`--reset-id`)** for switching Discord apps or cleaning local config.
- **Optional Spotify Web API mode** (OAuth 2.0) for tracking playback on phones/consoles and pulling original Spotify artwork directly.

## Requirements

- Windows 10/11 (for zero-config SMTC mode)
- Python 3.10+
- Discord Desktop running on the same PC

## Quick Start

### 1. Create a Discord Application
1. Open the [Discord Developer Portal](https://discord.com/developers/applications).
2. Click **New Application** and give it a name like **`Music`** or **`Spotify Lyrics`**.
   > Avoid naming the app simply `Spotify` — Discord can filter or conflict with custom apps sharing the built-in Spotify integration name.
3. Open **General Information** and copy your **Application ID**.

### 2. Run the app
Double-click **`start.bat`** (automatically creates `.venv`, installs dependencies, and launches `main.py`), or run:
```bat
start.bat --lang en
```
On first launch, paste your **Application ID** — it will be saved locally to `config.json` (which is ignored by `.gitignore`).

Keep the console window open while you want the Rich Presence shown in your Discord profile.

> **Test without Spotify:** `start.bat --test-rpc` sends a 30-second test activity to verify your Discord profile settings.

## CLI Options

| Flag | Description |
| :--- | :--- |
| `--lang ru\|en` | Interface language (Russian or English) |
| `--reset-id` | Clear the saved `discord_client_id` in `config.json` |
| `--test-rpc` | Send a 30-second test presence to Discord |
| `--dry-run` | Show track and lyrics in console without connecting to Discord |
| `--no-ui` | Line-by-line log output instead of the refreshing dashboard |
| `--source auto\|smtc\|spotify_api` | Override the track source |
| `--offset <ms>` | Shift lyric timing (`+` earlier, `-` later) |
| `--activity-type listening\|playing` | Override Discord activity type |

## Configuration (`config.json`)

Created on first launch (see [`config.example.json`](config.example.json)):

| Key | Default | Description |
| :--- | :--- | :--- |
| `discord_client_id` | `""` | Discord Application ID (or `DISCORD_CLIENT_ID` env var) |
| `language` | `"ru"` | UI language: `"ru"` or `"en"` |
| `source` | `"auto"` | `"auto"`, `"smtc"`, or `"spotify_api"` |
| `poll_interval` | `0.25` | Local polling interval (seconds) |
| `min_rpc_update_interval` | `4.0` | Minimum interval between regular Discord updates (seconds) |
| `display_mode` | `"stacked_lyrics"` | `"stacked_lyrics"`, `"title_and_lyric"`, or `"lyric_and_track"` |
| `activity_type` | `"listening"` | `"listening"` or `"playing"` |
| `status_display_type` | `"details"` | Member-list field priority: `"name"`, `"details"`, or `"state"` |
| `lyric_prefix` | `"♪ "` | Prefix for single-row lyric modes |
| `lyric_separator` | `" / "` | Separator for single-row grouped modes |
| `auto_group_lyrics` | `true` | Pack lines to fit `min_rpc_update_interval` |
| `max_grouped_lines` | `2` | Max lines per batch (`stacked_lyrics` always caps at 2 clean rows) |
| `lyric_offset_ms` | `0` | Manual lyric timing offset (ms) |
| `rpc_lead_ms` | `200` | Send updates slightly early (ms) to compensate for Discord render latency |
| `show_progress_bar` | `true` | Show track progress bar in Discord |
| `show_paused` | `true` | Keep showing track while paused (`false` clears status) |
| `show_spotify_button` | `true` | Add a "Listen on Spotify" button *(note: Discord hides custom RPC buttons from your own profile view; friends see them)* |
| `fetch_artwork` | `true` | Look up album artwork via iTunes/Deezer |
| `cache_lyrics` | `true` | Cache fetched lyrics in `.lyrics_cache.json` |
| `default_large_image` | `""` | Fallback Discord asset key or image URL when no cover matches |

### Optional: Spotify Web API Mode
If you listen on other devices or want exact original Spotify artwork for obscure tracks missing from iTunes/Deezer:
1. Create an app in the Spotify Developer Dashboard and add redirect URI `http://127.0.0.1:8888/callback`.
2. Fill in `spotify_client_id` and `spotify_client_secret` in `config.json` (or env vars `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`).
3. Leave `source` as `"auto"` or set it to `"spotify_api"`.

## Troubleshooting

- **Nothing shows in my Discord profile:**
  1. Make sure **Share your detected activities with others** is enabled under *Discord Settings → Activity Privacy*.
  2. Make sure your Discord status is not set to **Invisible**.
  3. Rename your Discord app if it is named simply `Spotify`.
  4. Try `start.bat --test-rpc --activity-type playing`.
- **Discord skips rapid updates:** increase `min_rpc_update_interval` in `config.json` (e.g. `6.0`–`15.0`).
- **Missing cover art for an underground track:** the matcher intentionally returns no cover rather than showing a wrong artist/version; use `default_large_image` or enable `spotify_api` mode.

## Tests

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## License

[MIT](LICENSE)
