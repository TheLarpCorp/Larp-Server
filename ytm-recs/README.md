# ytm_recs: YouTube Music recommendations for Larpify

A small FastAPI service on port **4610**. It hands your self-hosted player YouTube Music's own recommendations (radio/up next, home feed, moods, personal mixes) through [ytmusicapi](https://github.com/sigma67/ytmusicapi) **1.12.4**. It does not re-implement the algorithm. On top, it applies a few session rules of your own: no repeats within 3 h, no artist twice in a row, and it remembers skips.

Python 3.12, Windows 10, LAN only.

## Install (exact commands)

```powershell
cd C:\path\to\larpify\ytm-recs
& "C:\Program Files\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.toml config.toml
.\.venv\Scripts\python.exe -m ytm_recs selftest
```

`selftest` works without any account (anonymous mode).

> **Tested 2026-12-04:** OAuth login completes, but YouTube Music then answers **HTTP 400 Bad Request** to every music call (search, home, radio, library, history) made with the OAuth token. Only `get_account_info` works. **Browser mode works** and is what this install uses. OAuth is kept in case YouTube starts accepting it again.

## Sign in with your Google account (OAuth)

Since November 2024, ytmusicapi's OAuth needs **your own Google Cloud OAuth client**. Per the ytmusicapi docs, YouTube Music requires a Client ID and Secret for the YouTube Data API. ytmusicapi 1.12.4 refuses an `oauth.json` without one.

### 1. Create the Google Cloud OAuth client (one time, about 5 minutes)

1. Open https://console.cloud.google.com/ and sign in with the Google account you use for YouTube Music.
2. Top bar, **Select a project**, then **New project**. Name it e.g. `larpify`, then **Create**, and select it.
3. **APIs & Services > Library**: search **YouTube Data API v3**, open it, and click **Enable**.
4. **APIs & Services > OAuth consent screen** (in newer consoles: **Google Auth Platform > Branding / Audience**):
   - User type **External**, app name `larpify`, your email as support and developer contact. Save.
   - **Audience / Test users**: add your own Google address. The app stays in *Testing*, so only listed test users can sign in.
5. **APIs & Services > Credentials > Create credentials > OAuth client ID**:
   - Application type: **TVs and Limited Input devices**, name `larpify-tv`, then **Create**.
   - Copy the **Client ID** and **Client secret**.
6. Put them in `config.toml`:
   ```toml
   [auth]
   mode = "oauth"
   client_id = "1234-abc.apps.googleusercontent.com"
   client_secret = "GOCSPX-..."
   ```
   `config.toml` is in `.gitignore`. Keep it out of any repo.

> Note: while the consent screen is in *Testing*, Google may expire refresh tokens after about 7 days. You would then see `AUTH_EXPIRED` and need to log in again. Publishing the app ("In production") avoids that, but Google may ask for verification for the YouTube scope. This is Google policy, not something this service controls.

### 2. First login

```powershell
.\.venv\Scripts\python.exe -m ytm_recs login
```

It prints the verification URL that Google returns, and a code. Open the URL on any device, enter the code, and approve. The token is written to `<config_dir>\oauth.json`. Its permissions are restricted to you, SYSTEM and Administrators (icacls). Tokens refresh automatically, and the refreshed token is written back to the same file.

A desktop app can do the same through the API: `POST /auth/login/start` returns `{verification_url, user_code}`. Then call `GET /auth/login/poll` every few seconds until `done` or `error`.

`python -m ytm_recs logout` deletes `oauth.json`.

### Fallback: browser headers

If OAuth is rejected, set `mode = "browser"` and create `browser.json` from a logged-in music.youtube.com session. In DevTools > Network, filter `/browse` and copy the request headers. Then:

```powershell
.\.venv\Scripts\ytmusicapi.exe browser --file "D:\media\config\ytm-recs\browser.json"
```

Per ytmusicapi's docs this stays valid as long as that browser session does (about 2 years unless you log out).

If auth fails at startup or a refresh fails later, the service logs `... Re-run login. Using anonymous mode.` and keeps serving anonymous results. `/auth/status` shows the error.

## Run as a Windows service (NSSM)

From an **administrator** PowerShell:

```powershell
$dir = "C:\path\to\larpify\ytm-recs"
nssm install larpify-ytm-recs "$dir\.venv\Scripts\python.exe" "-m ytm_recs serve"
nssm set larpify-ytm-recs AppDirectory $dir
nssm set larpify-ytm-recs AppEnvironmentExtra "YTM_RECS_CONFIG=$dir\config.toml"
nssm set larpify-ytm-recs AppStdout D:\media\logs\larpify-ytm-recs.log
nssm set larpify-ytm-recs AppStderr D:\media\logs\larpify-ytm-recs.log
nssm set larpify-ytm-recs Start SERVICE_AUTO_START
nssm start larpify-ytm-recs
New-NetFirewallRule -DisplayName "Larpify ytm-recs" -Group Larpify -Direction Inbound -Action Allow -Protocol TCP -LocalPort 4610 -Profile Private -RemoteAddress LocalSubnet
```

The service runs as LocalSystem, which can read `oauth.json` (SYSTEM is in its ACL). Do the `login` step before starting the service, or use `/auth/login/*`.

### Daily ytmusicapi update (optional)

YouTube changes its responses, and ytmusicapi releases fixes. `python -m ytm_recs update` runs `pip install -U ytmusicapi` and then `selftest`. **This leaves the pinned version.** Only schedule it if you prefer "latest" over "pinned":

```powershell
schtasks /Create /TN "Larpify ytm-recs update" /SC DAILY /ST 04:30 /RU SYSTEM /TR "\"C:\path\to\larpify\ytm-recs\.venv\Scripts\python.exe\" -m ytm_recs --config \"C:\path\to\larpify\ytm-recs\config.toml\" update"
```

Restart the service afterwards (`nssm restart larpify-ytm-recs`) to load the new version.

## CLI

```
python -m ytm_recs [--config PATH] login | logout | status | radio <video_id> [-n 20] [--more 20] | home | selftest | serve | update
```

## API (port 4610)

| Method | Path | Returns |
|---|---|---|
| GET | `/health` | `{ok, auth_mode}` |
| GET | `/auth/status` | `{mode, requested_mode, account_name, token_expires_at, token_expires_in_s, error}` |
| POST | `/auth/login/start` | `{verification_url, user_code, expires_in, interval}` |
| GET | `/auth/login/poll` | `{status: pending\|done\|error\|idle, message?, account_name?}` |
| POST | `/auth/logout` | auth status |
| GET | `/radio?video_id=&n=10` | `{session_id, tracks[], continuation}` |
| GET | `/radio/more?session_id=&n=10` | `{session_id, tracks[], continuation, exhausted}` |
| GET | `/home?limit=10` | `[{shelf_title, items[]}]`; items are tracks (`kind: "track"`) or `{kind: playlist\|album, id, playlist_id, title, subtitle, thumbnail_url}` |
| GET | `/moods` | `[{section, title, params}]` |
| GET | `/moods/{params}?tracks_from=1&n=50` | `{playlists[], tracks[]}` (tracks from the first `tracks_from` playlists) |
| GET | `/mixes` | `[{name, playlist_id, thumbnail_url, shelf_title}]` ("My Mix N", "My Supermix", "Discover Mix", …) |
| GET | `/mixes/{name}?n=100` | the mix plus `tracks[]` |
| GET | `/playlist/{playlist_id}?n=100` | `tracks[]` |
| GET | `/search?q=&filter=songs\|videos\|albums\|artists&n=20` | tracks (songs/videos) or `{kind: album\|artist, id, ...}` |
| POST | `/played` `{video_id, seconds_played, duration_s?, artists?}` | `{video_id, skipped, history}` |
| POST | `/rate` `{video_id, rating: like\|dislike\|none}` | `{video_id, rating}` |
| GET | `/selftest` | per-feature OK/FAIL list |

### Downloads into the music library

| Method | Path | Returns |
|---|---|---|
| POST | `/download` `{video_id}` or `{album_id}` (`MPRE…` / `OLAK5uy_…`) or `{playlist_id}` | `{job_id, kind, state, counts, items[]}` |
| GET | `/downloads` | all jobs, newest first |
| GET | `/downloads/{job_id}` | one job; items have `state: queued\|downloading\|done\|skipped\|failed`, `path`, `error` |
| GET | `/library/track/{video_id}` | `{video_id, path}` or 404 if not downloaded |

Flow:
1. ytmusicapi supplies album, artist, year, track number and the 544 px cover.
2. yt-dlp 2026.11.23 (Python package, using node.exe as its JS runtime) fetches the best audio stream without re-encoding (usually Opus, about 130–160 kbps).
3. mutagen writes the tags and embedded cover.
4. The file is saved as `D:\media\data\music\Album Artist\Album (Year)\NN - Title.ext` plus `cover.jpg`. Tracks without an album go to `Artist\Singles\`.
5. After each job, Navidrome is asked to rescan.

Already-downloaded tracks are skipped, matched by videoId, by the same album/track path, or by title within the album (YouTube Music often has several videoIds for one song). One track at a time, with a 1–3 s pause between tracks.

CLI: `python -m ytm_recs download <video_id|album_id|playlist_id>` (waits and prints each track).

Track model: `{video_id, title, artists[], album, duration_s, thumbnail_url, is_explicit, set_video_id, like_status}`. Podcast episodes, unavailable items and items without a videoId are dropped, and tracks are deduped by `video_id`.

Errors: `{"error": {"code", "message"}}` with codes `AUTH_REQUIRED`/`AUTH_EXPIRED` (401), `RATE_LIMITED` (429), `UPSTREAM_CHANGED`/`UPSTREAM_ERROR` (502), `NOT_FOUND` (404), `BAD_REQUEST`/`LOGIN_NOT_CONFIGURED` (400).

## How it works

- **Radio continuation**: ytmusicapi's `get_watch_playlist()` follows continuations internally but never returns the token. So `/radio` sends the same `next` request that `get_watch_playlist(radio=True)` sends, and keeps `nextRadioContinuationData`. `/radio/more` then asks for the *next page of the same radio*, the way YT Music's endless autoplay does. This uses ytmusicapi's private `YTMusic._send_request`. If that or the response layout changes, the service logs it and falls back to a new radio seeded from the last delivered track, deduped against everything already seen. `continuation: false` in the response tells you this happened.
- **Session rules** (`rules.py`, pure functions): drop tracks played in the last `recent_hours` or already in this radio's queue. Drop tracks skipped `track_skip_limit`+ times (ever). Drop artists skipped `artist_skip_limit`+ times since the service started. Avoid the same artist twice in a row by holding a clashing track back to the next slot where it fits. Nothing else is reordered.
- **Skips**: `/played` with `seconds_played < 30` counts as a skip (unless the track is shorter than that and was played to the end). Plays are logged in `plays.sqlite3`.
- **History** (`add_to_history = true`): non-skipped plays call `get_song` and then `add_history_item`. ytmusicapi documents HTTP 204 as success.
- **Reliability**: a single shared client, calls serialised and spaced by `min_request_interval_s`. Retries on 429/5xx and network errors (1 s, 2 s, 4 s). Home, moods and mixes are cached for 30 minutes. Radio sessions are kept in memory (6 h, at most 50).
- **Secrets**: tokens and cookies are never logged. A redaction filter scrubs `Bearer …`, `*_token` and Google cookie values from every log line.

## Troubleshooting

| Symptom | Fix |
|---|---|
| `LOGIN_NOT_CONFIGURED` | Set `client_id`/`client_secret`. If Google rejected them: check them, check that **YouTube Data API v3** is enabled, and check that the client type is **TVs and Limited Input devices**. |
| `/auth/status` shows `error: ... Re-run login` | Run `python -m ytm_recs login` again, then restart the service. |
| Login says `access_denied` | Add your address under **Test users** on the consent screen. |
| `UPSTREAM_CHANGED` | YouTube changed a response. Run `python -m ytm_recs update` (or wait for a ytmusicapi release), then `selftest`. |
| `RATE_LIMITED` | Back off. Raise `min_request_interval_s`. |
| `/mixes` is empty | Personal mixes need a signed-in account. Anonymous home feeds have none. |
| `continuation: false` in radio | The continuation fallback is active (see "How it works"). Run `selftest` and update ytmusicapi. |

## Tests

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m pytest -q
```

The fixtures in `tests/fixtures/` are real anonymous ytmusicapi 1.12.4 responses, recorded on 2026-12-04 and trimmed.
