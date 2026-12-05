# Larpify server endpoints

Server laptop: **<server-ip>**. Everything is reachable from the home network only (Windows firewall: Private profile, LocalSubnet).
Last checked 2026-12-04.

> This file contains LAN passwords. Keep it out of any public repo.

| Service | Base URL | Auth |
|---|---|---|
| ytm-recs (YouTube Music recommendations + downloads) | `http://<server-ip>:4610` | none |
| Navidrome (your library, Subsonic API) | `http://<server-ip>:4533/rest/` | `admin` / `<your-password>` |
| Lidarr (album requests) | `http://<server-ip>:8686/api/v1` | header `X-Api-Key` |
| Prowlarr (indexers, web UI) | `http://<server-ip>:9697` | none from the LAN |
| Deluge (torrents, web UI) | `http://<server-ip>:8113` | password `<your-password>` |

---

## 1. ytm-recs: port 4610

Base: `http://<server-ip>:4610`. No login. Signed in to YouTube Music to your account (browser-cookie mode).

### Status and sign-in

| Method | Path | Returns |
|---|---|---|
| GET | `/health` | `{ok, auth_mode}` |
| GET | `/auth/status` | `{mode, requested_mode, account_name, token_expires_at, token_expires_in_s, error}` |
| POST | `/auth/login/start` | `{verification_url, user_code, expires_in, interval}`. Google OAuth; YouTube Music rejects OAuth tokens (HTTP 400), so this is not used. |
| GET | `/auth/login/poll` | `{status: pending\|done\|error\|idle, message?}` |
| POST | `/auth/logout` | auth status |
| GET | `/selftest` | `[{check, ok, detail}]`: calls every feature once |

### Recommendations

| Method | Path | Returns |
|---|---|---|
| GET | `/radio?video_id=&n=10` | `{session_id, tracks[], continuation}` |
| GET | `/radio/more?session_id=&n=10` | `{session_id, tracks[], continuation, exhausted}`. Next page of the same radio (endless autoplay). |
| GET | `/home?limit=10` | `[{shelf_title, items[]}]`. Item = track (`kind: "track"`) or `{kind: "playlist"\|"album", id, playlist_id, title, subtitle, thumbnail_url}`. |
| GET | `/moods` | `[{section, title, params}]` |
| GET | `/moods/{params}?tracks_from=1&n=50` | `{playlists[], tracks[]}` |
| GET | `/mixes` | `[{name, playlist_id, thumbnail_url, shelf_title}]` ("My Supermix", "My Mix 1–6", "Discover Mix") |
| GET | `/mixes/{name}?n=100` | the mix plus `tracks[]`, e.g. `/mixes/My Mix 1` |
| GET | `/playlist/{playlist_id}?n=100` | `tracks[]` |
| GET | `/search?q=&filter=songs\|videos\|albums\|artists&n=20` | tracks (songs/videos), or `{kind: "album"\|"artist", id, ...}` |

Session rules applied to radio:
- No track played in the last 3 hours, and nothing already in the queue.
- No artist twice in a row, where avoidable.
- Tracks skipped 2+ times are dropped.
- An artist skipped 3+ times is dropped until the service restarts.
- Otherwise YouTube Music's own order is kept.

### Artist pictures (Genius)

| Method | Path | Returns |
|---|---|---|
| GET | `/artist/image?name=Juice%20WRLD` | `{name, genius_id, image_url, header_image_url, url}`. `image_url` = square profile picture, `header_image_url` = wide banner; either can be `null` when Genius has none. Genius has no logos. Cached 30 days (misses 1 day). 404 `NOT_FOUND` when Genius has no artist with that name; 400 `LOGIN_NOT_CONFIGURED` when `GENIUS_ACCESS_TOKEN` is missing. |

### Feedback

| Method | Path | Body | Returns |
|---|---|---|---|
| POST | `/played` | `{video_id, seconds_played, duration_s?, artists?}` | `{video_id, skipped, history}`. Under 30 s counts as a skip. |
| POST | `/rate` | `{video_id, rating: "like"\|"dislike"\|"none"}` | `{video_id, rating}` (changes your real YouTube Music account) |

### Downloads into the music library

| Method | Path | Body / returns |
|---|---|---|
| POST | `/download` | `{video_id}` or `{album_id}` (`MPRE…` / `OLAK5uy_…`) or `{playlist_id}` → `{job_id, kind, state, counts, items[]}` |
| POST | `/download/queue` | `{video_ids: [...]}` → one job, downloaded one after another in that order. Returns instantly. |
| GET | `/downloads` | all jobs, newest first |
|  | priority | Optional `"priority": "now"|"normal"` on `POST /download` and `POST /download/queue`. Default: `"now"` for a 1-song job, else `"normal"`; radio prefetch is always `"normal"`. Items of `"now"` jobs are downloaded before any other queued item (the song in progress finishes; nothing is cancelled). Every job JSON has `priority`. |
| GET | `/downloads/{job_id}` | `items[]` with `state: queued\|downloading\|done\|skipped\|failed`, `path`, `error` |
| GET | `/downloadsong?video_id=` | The song as an **MP3 file** (`audio/mpeg`, `Content-Disposition: attachment; filename="Artist - Title.mp3"`), with tags and cover. LAME VBR V0, about 245 kbps. If the song is not in the library yet, it is downloaded first (ahead of other downloads), so the request can take 10–60 s; songs already in the library answer in under a second. Errors: 502 `UPSTREAM_ERROR` if the download or conversion fails, 422 without `video_id`. Open it as a link (`<a href=... download>`) or save the response body. |
| GET | `/library/track/{video_id}` | `{video_id, path}`, or 404 if not downloaded |

Every track returned by `/radio` and `/radio/more` (plus the seed) is queued for download automatically, so the next songs are on disk before the player reaches them. Music videos and uploads without an album are swapped for the official song (same title and artist); if there is none, the file is tagged as a one-track release named after the song (never "Unknown Album"). yt-dlp retries 3 times.

Files land in `D:\media\data\music\Album Artist\Album (Year)\NN - Title.opus` with tags and cover. Navidrome is rescanned after each job. Tracks already present are skipped.

### Track object

```json
{"video_id": "K0HSD_i2DvA", "title": "Around the World", "artists": ["Daft Punk"], "album": "Homework",
 "duration_s": 430, "thumbnail_url": "https://...", "is_explicit": false, "set_video_id": null, "like_status": null}
```

### Errors

`{"error": {"code": "...", "message": "..."}}`

| Code | HTTP |
|---|---|
| `AUTH_REQUIRED`, `AUTH_EXPIRED` | 401 |
| `RATE_LIMITED` | 429 |
| `UPSTREAM_CHANGED`, `UPSTREAM_ERROR` | 502 |
| `NOT_FOUND` | 404 |
| `BAD_REQUEST`, `LOGIN_NOT_CONFIGURED` | 400 |

---

## 2. Navidrome: port 4533 (Subsonic API)

Base: `http://<server-ip>:4533/rest/`. Navidrome 0.65.0, OpenSubsonic. Web UI: `http://<server-ip>:4533`.

Every call takes:

| Param | Value |
|---|---|
| `u` | `admin` |
| `t` | `md5(password + salt)` |
| `s` | random salt |
| `v` | `1.16.1` |
| `c` | your app name |
| `f` | `json` |

Tested on this server:

| Endpoint | Use |
|---|---|
| `ping.view` | health |
| `search3.view?query=` | search the library |
| `getAlbum.view?id=` | album + songs |
| `getCoverArt.view?id=` | cover image |
| `startScan.view` | rescan the library |
| `getScanStatus.view` | scan progress |

Standard Subsonic endpoints Navidrome supports, not called in testing:

| Endpoint | Use |
|---|---|
| `stream.view?id=` | play a song |
| `getSong.view?id=` | song details |
| `getArtists.view` / `getArtist.view?id=` | browse artists |
| `getAlbumList2.view?type=newest` | album lists |
| `scrobble.view?id=` | report a play |
| `star.view` / `unstar.view` | favourites |

Library folder: `D:\media\data\music` (own scan every hour, plus a rescan after each ytm-recs download).

---

## 3. Lidarr: port 8686

Base: `http://<server-ip>:8686/api/v1`. Header: `X-Api-Key: <ApiKey>`, from the `<ApiKey>` line in `D:\media\config\lidarr\config.xml`. Lidarr 3.2.1.5196 (develop).

Endpoints used on this server:

| Method | Path | Use |
|---|---|---|
| GET | `/system/status` | version |
| GET | `/artist/lookup?term=` | find an artist |
| POST | `/artist` | add an artist |
| GET | `/album?artistId=` | albums of an artist |
| PUT | `/album/monitor` | `{albumIds, monitored}` |
| POST | `/command` | `{name: "AlbumSearch", albumIds: []}` |
| GET | `/command/{id}` | command status |
| GET | `/queue` | downloads in progress |
| GET | `/release?albumId=` | search results and rejections |

Notes:
- Lidarr downloads only through torrents (Deluge), and needs indexers added in Prowlarr first.
- The Tubifarry YouTube indexer and client are **disabled** because they crash Lidarr. Use ytm-recs `/download` for YouTube.

---

## 4. Admin web UIs (browser only)

| App | URL | Login |
|---|---|---|
| Prowlarr | `http://<server-ip>:9697` | none from the LAN |
| Deluge | `http://<server-ip>:8113` | password `<your-password>` |
| Lidarr | `http://<server-ip>:8686` | none from the LAN |

Ports 9696, 8112 and 58846 on this laptop belong to a separate media setup (another Prowlarr and Deluge). Don't use them for Larpify.

## Not running

- **Port 4600** (gateway): planned on the laptop but not installed. The main PC's Phase 2 replaces it.
- **slskd / Soulseek (port 5030):** not installed, because there are no Soulseek credentials.
