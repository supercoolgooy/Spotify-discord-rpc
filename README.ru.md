# Spotify Lyrics → Discord RPC

> [English](README.md) | **Русский**

Программа берёт текущий трек из **Spotify**, подгружает синхронный текст песни (LRC) через **LRCLIB** и проверенную обложку альбома, после чего отображает всё это в **Discord Rich Presence** как статус **«Слушает ...»** с прогресс-баром. На Windows работает **без регистрации в Spotify API**.

## Возможности

- **Работает сразу без Spotify API** — на Windows читает текущий трек через Windows SMTC (`winrt-Windows.Media.Control`) с плавной интерполяцией позиции.
- **Синхронный текст через LRCLIB** — очистка тегов вроде `(Remastered)` и `(feat. ...)`, локальное кэширование и защита от пословных (караоке) LRC: программа автоматически выбирает нормальную построчную версию, а если её нет — склеивает слова в читаемые фразы.
- **Аккуратный режим `stacked_lyrics`:**
  - **1-я строка (жирная):** `Название группы - Название песни`
  - **2-я строка (обычная):** строка текста 1
  - **3-я строка (обычная):** строка текста 2 (тем же шрифтом, без `/`)
- **Точный подбор обложек** (iTunes Search API + Deezer) со строгим скорингом по названию, всем исполнителям, альбому и длительности — не подставляет чужие треки и отсеивает случайные `slowed`/`remix`/сиквелы.
- **Защита от rate-limit Discord** — расчёт пачек строк под `min_rpc_update_interval`, упреждение `rpc_lead_ms`, определение перемотки и авто-переподключение.
- **Два языка интерфейса (`ru` / `en`)** через `--lang` или `config.json`.
- **Сброс Application ID (`--reset-id`)** для смены приложения или очистки локального конфига.
- **Опциональный режим Spotify Web API** (OAuth 2.0) для отслеживания треков с телефона/консоли и загрузки оригинальных обложек напрямую из Spotify.

## Требования

- Windows 10/11 (для режима SMTC без ключей)
- Python 3.10+
- Запущенный Discord Desktop

## Быстрый старт

### 1. Создайте Discord Application
1. Откройте [Discord Developer Portal](https://discord.com/developers/applications).
2. Нажмите **New Application** и назовите его, например **`Music`** или **`Spotify Lyrics`**.
   > Лучше не называть приложение просто `Spotify`, чтобы избежать конфликта со встроенной интеграцией Discord.
3. На вкладке **General Information** скопируйте **Application ID**.

### 2. Запустите программу
Запустите двойным кликом **`start.bat`** (сам создаст `.venv`, установит зависимости и запустит `main.py`):
```bat
start.bat
```
Для английского интерфейса:
```bat
start.bat --lang en
```
При первом запуске вставьте **Application ID** — он сохранится в локальный `config.json` (уже добавлен в `.gitignore`).

> **Важно:** не закрывайте окно консоли, пока хотите видеть статус в профиле Discord.
>
> **Проверка Discord RPC:** `start.bat --test-rpc` отправит тестовый статус на 30 секунд.

## Флаги командной строки

| Флаг | Описание |
| :--- | :--- |
| `--lang ru\|en` | Язык интерфейса (русский или английский) |
| `--reset-id` | Сбросить сохранённый `discord_client_id` в `config.json` |
| `--test-rpc` | Отправить тестовый статус в Discord на 30 секунд |
| `--dry-run` | Не подключаться к Discord (выводить трек и текст только в консоли) |
| `--no-ui` | Построчный вывод логов вместо обновляемой панели |
| `--source auto\|smtc\|spotify_api` | Переопределить источник трека |
| `--offset <мс>` | Смещение текста (`+` раньше, `-` позже) |
| `--activity-type listening\|playing` | Сменить тип активности Discord |

## Настройки (`config.json`)

Создаётся при первом запуске (пример в [`config.example.json`](config.example.json)):

| Параметр | По умолчанию | Описание |
| :--- | :--- | :--- |
| `discord_client_id` | `""` | Discord Application ID (или переменная `DISCORD_CLIENT_ID`) |
| `language` | `"ru"` | Язык интерфейса: `"ru"` или `"en"` |
| `source` | `"auto"` | `"auto"`, `"smtc"` или `"spotify_api"` |
| `poll_interval` | `0.25` | Частота локального опроса (сек) |
| `min_rpc_update_interval` | `4.0` | Мин. интервал обновлений в Discord (сек) |
| `display_mode` | `"stacked_lyrics"` | `"stacked_lyrics"`, `"title_and_lyric"` или `"lyric_and_track"` |
| `activity_type` | `"listening"` | `"listening"` или `"playing"` |
| `status_display_type` | `"details"` | Что показывать в списке участников: `"name"`, `"details"` или `"state"` |
| `lyric_prefix` | `"♪ "` | Префикс для однострочных режимов |
| `lyric_separator` | `" / "` | Разделитель для однострочных режимов |
| `auto_group_lyrics` | `true` | Подбор пачек строк под `min_rpc_update_interval` |
| `max_grouped_lines` | `2` | Максимум строк за обновление (в `stacked_lyrics` всегда до 2 отдельных строк) |
| `lyric_offset_ms` | `0` | Ручное смещение текста (мс) |
| `rpc_lead_ms` | `200` | Опережение отправки (мс) для компенсации задержки отрисовки в Discord |
| `show_progress_bar` | `true` | Показывать полосу прогресса в Discord |
| `show_paused` | `true` | Показывать трек на паузе (`false` скрывает статус) |
| `show_spotify_button` | `true` | Кнопка «Слушать в Spotify» *(Discord прячет кастомные RPC-кнопки при просмотре своего профиля — её видят друзья)* |
| `fetch_artwork` | `true` | Подгружать обложку через iTunes/Deezer |
| `cache_lyrics` | `true` | Кэшировать тексты в `.lyrics_cache.json` |
| `default_large_image` | `""` | Запасной ключ ассета или URL обложки, если обложка не найдена |

### Необязательно: Spotify Web API
Если вы слушаете Spotify с других устройств или хотите 100% оригинальные обложки даже для редких треков, которых нет в iTunes/Deezer:
1. Создайте приложение в Spotify Developer Dashboard и добавьте Redirect URI `http://127.0.0.1:8888/callback`.
2. Укажите `spotify_client_id` и `spotify_client_secret` в `config.json` (или через переменные `SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`).
3. Оставьте `source` как `"auto"` или укажите `"spotify_api"`.

## Частые вопросы

- **В профиле ничего не показывается:**
  1. Включите **«Делиться активностью с другими»** в *Настройки Discord → Конфиденциальность активности*.
  2. Убедитесь, что статус не **«Невидимый»**.
  3. Переименуйте приложение, если оно называется просто `Spotify`.
  4. Проверьте `start.bat --test-rpc --activity-type playing`.
- **Discord пропускает обновления:** увеличьте `min_rpc_update_interval` в `config.json` до `6.0`–`15.0`.
- **Нет обложки у андеграунд-трека:** программа намеренно не подставляет чужую обложку — можно задать `default_large_image` или включить `spotify_api`.

## Тесты

```bat
.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## Лицензия

[MIT](LICENSE)
