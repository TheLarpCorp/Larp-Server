# Larpify: self-hosted music streaming on your LAN

Larpify turns a spare Windows laptop into a 24/7 music server for your home network:

- **Your own library**, streamed by [Navidrome](https://www.navidrome.org/) (Subsonic API).
- **YouTube Music recommendations** (radio, home feed, moods, your personal mixes) from the `ytm-recs` service.
- **Automatic downloads**: every song you play or queue is downloaded with yt-dlp, tagged (album, track number,
  cover) and added to the library, so it plays from your own server from then on.
- **Artist pictures** (profile photo and banner) from the Genius API.
- Album requests through Lidarr + Prowlarr + Deluge (torrents), optional Soulseek (slskd).

A desktop app and a gateway (on another PC) talk to this server. They live in
[Larp-Client](https://github.com/TheLarpCorp/Larp-Client); see [Connect the Gateway and desktop app](#5-connect-the-gateway-and-desktop-app).

```
 Desktop app / Gateway (main PC)
          │  HTTP on the LAN
          ▼
 ┌──────────────────────── server laptop (Windows 10/11) ─────────────────────────┐
 │ ytm-recs :4610 ── ytmusicapi ──► YouTube Music (recommendations)                │
 │     │      └──── Genius API ───► artist pictures                                │
 │     └─ yt-dlp + ffmpeg ─► D:\media\data\music ◄── Lidarr :8686 ◄── Prowlarr :9697│
 │                                   │                  └── Deluge :8113 (torrents)│
 │                                   ▼                                             │
 │                           Navidrome :4533 (streams your library)                │
 └─────────────────────────────────────────────────────────────────────────────────┘
```

Everything runs as native Windows services (NSSM). No Docker or WSL. Nothing is exposed to the internet: the
firewall only lets in devices on your local subnet.

## Repository layout

| Path | What it is |
|---|---|
| `install.cmd`, `install.ps1` | Phase 1 installer: packages, services, wiring, firewall, power settings |
| `config.psd1` | Installer settings (root folder, ports, passwords, Soulseek) |
| `uninstall.ps1` | Removes what the installer added (asks before each step) |
| `ytm-recs/` | The YouTube Music + downloads + artist pictures service (Python 3.12, FastAPI) |
| `ENDPOINTS.md` | Every endpoint your apps can call, with examples |
| `HANDOFF.md`, `CLAUDE.md` | Build notes and the history of what was tested |

## What you need

- A Windows 10 or 11 PC that can stay on (a laptop on a charger is fine), on the same network as your other devices.
  About 2 GB free for the apps, plus room for music (a 4-minute song is about 4 MB as Opus).
- Administrator rights on it, and `winget` (included in Windows 10 21H1+ and Windows 11).
- **Node.js** (`winget install OpenJS.NodeJS.LTS`). yt-dlp uses it to solve YouTube's JavaScript challenges.
- A YouTube Music account (for personal mixes; recommendations also work without one).
- A free Genius account for artist pictures.

## Setup

All commands are PowerShell. Run the ones marked **admin** from an administrator PowerShell.

### 1. Get the code

```powershell
git clone https://github.com/TheLarpCorp/Larp-Server.git C:\larpify
cd C:\larpify
```

Any folder works. The examples below use `C:\larpify`.

### 2. Configure and run the installer

Edit `config.psd1`:

| Setting | What to put |
|---|---|
| `Root` | Where apps, config and music go, e.g. `D:\media`. Keep it on one drive. |
| `Ports` | Change a port only if another program already uses it. |
| `DelugeWebPassword`, `NavidromeAdminPassword` | Your passwords, or leave `''` and the installer generates random ones (shown at the end, stored in `<Root>\config\secrets.json`). |
| `SoulseekUsername`, `SoulseekPassword` | Optional. Leave empty to skip Soulseek. |
| `InstallTubifarry` | Set to `$false`. Tubifarry's YouTube download client crashed Lidarr 3.2.1 in testing; `ytm-recs` handles YouTube downloads instead. |

Then double-click `install.cmd` and accept the admin prompt. It is safe to run again. It installs ffmpeg, yt-dlp,
NSSM, Python 3.12 and Deluge with winget, downloads Lidarr, Prowlarr and Navidrome, and creates the services
`larpify-deluged`, `larpify-deluge-web`, `larpify-lidarr`, `larpify-prowlarr` and `larpify-navidrome`. It also turns off
sleep, hibernate and the lid-close action, and opens the firewall for your local subnet. Read the summary at the end;
the log is at `<Root>\logs\install.log`.

### 3. Set up ytm-recs

```powershell
cd C:\larpify\ytm-recs
& "C:\Program Files\Python312\python.exe" -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item config.example.toml config.toml
Copy-Item .env.example .env
```

Edit `config.toml`:

- `[paths] config_dir`: where ytm-recs keeps its sign-in file and databases, e.g. `D:/media/config/ytm-recs`.
- `[download] music_dir`: your Navidrome music folder, e.g. `D:/media/data/music`.
- `[navidrome] user` / `password`: the Navidrome admin from step 2, so new downloads appear in Navidrome straight away.

#### Sign in to YouTube Music (browser mode)

YouTube Music currently rejects OAuth tokens for music calls (HTTP 400), so use browser mode:

1. In `config.toml` set `[auth] mode = "browser"`.
2. In a desktop browser, open https://music.youtube.com while signed in. Open DevTools (F12) → **Network**, type
   `browse` in the filter box, then click anything on the page.
3. Click a `browse?...` request → **Headers** → copy all **Request Headers**.
4. Run this and paste the headers when asked (end with Enter, then Ctrl+Z, Enter):
   ```powershell
   .\.venv\Scripts\ytmusicapi.exe browser --file "D:\media\config\ytm-recs\browser.json"
   ```
   Use your `config_dir` in the path. The file contains your session cookies: never share or commit it. It stays valid
   until you sign out of that browser session.

To skip sign-in, leave `mode = "anonymous"`: radio, search, home and moods still work, without your personal mixes.

#### Genius API (artist pictures)

1. Sign in at https://genius.com and open https://genius.com/api-clients → **New API Client**.
2. App name `larpify`, website URL e.g. `http://localhost`. Save.
3. Click **Generate Access Token** and copy it, plus the Client ID and Client Secret.
4. Put them in `ytm-recs\.env`:
   ```
   GENIUS_CLIENT_ID=...
   GENIUS_CLIENT_SECRET=...
   GENIUS_ACCESS_TOKEN=...
   ```
   Only `GENIUS_ACCESS_TOKEN` is used for requests. `.env` is git-ignored. Environment variables with the same names
   override the file.

#### Check it, then install it as a service (admin)

```powershell
.\.venv\Scripts\python.exe -m pytest -q          # needs: pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m ytm_recs selftest  # calls YouTube Music once per feature
.\install-service.ps1                            # admin: NSSM service larpify-ytm-recs + firewall rule for 4610
```

### 4. Verify from another device

Find the server's IP with `ipconfig` (the IPv4 address of the Wi-Fi or Ethernet adapter, e.g. `192.168.1.20`).
Reserve that address for the server in your router (DHCP reservation) so it never changes. Then, from your main PC:

```powershell
Invoke-RestMethod http://<server-ip>:4610/health
Invoke-RestMethod "http://<server-ip>:4610/artist/image?name=Daft%20Punk"
Invoke-RestMethod "http://<server-ip>:4533/rest/ping.view?u=admin&p=<password>&v=1.16.1&c=test&f=json"
```

Open Navidrome at `http://<server-ip>:4533` in a browser. Prowlarr (`:9697`) needs indexers added by hand before
Lidarr can find albums.

### 5. Connect the Gateway and desktop app

The desktop app never talks to this server directly. It talks to the **Gateway** on your main PC (`127.0.0.1:4600`),
and the Gateway talks to Navidrome and ytm-recs here. Both are in [Larp-Client](https://github.com/TheLarpCorp/Larp-Client).

```
 Desktop app ──► Gateway (main PC, 127.0.0.1:4600) ──► this server: Navidrome :4533 + ytm-recs :4610
```

On the **main PC** (Python 3.12+ installed):

1. Clone the client and create its secrets file:
   ```powershell
   git clone https://github.com/TheLarpCorp/Larp-Client.git
   cd Larp-Client
   Copy-Item .env.example .env.local
   ```
2. Edit `.env.local`:

   | Key | Value |
   |---|---|
   | `LARPIFY_LAN_HOST` | This server's IP from step 4, e.g. `192.168.1.20` |
   | `NAVIDROME_USER` / `NAVIDROME_PASSWORD` | The Navidrome admin from step 2 (in `<Root>\config\secrets.json` if generated) |
   | `NAVIDROME_URL` / `YTM_RECS_URL` | Leave empty: they default to `http://<LAN_HOST>:4533` and `:4610` |

3. Install the Gateway (copies `.env.local` next to it):
   ```powershell
   powershell -ExecutionPolicy Bypass -File gateway\install-local.ps1
   ```
4. Install and open the desktop app (`Larpify_x.y.z_x64-setup.exe`, or build it as described in the client README).
   It starts the Gateway by itself. Keep **Settings → Gateway URL** at `http://127.0.0.1:4600`: never put this
   server's address there.
5. Check: open <http://127.0.0.1:4600/health> on the main PC. You want `"navidrome": true` and `"ytm_recs": true`.
   If either is `false`, run the step 4 checks from the main PC; the app also shows a banner naming the service that
   isn't answering.

If the server's IP changes, update `LARPIFY_LAN_HOST` in `.env.local` and re-run `gateway\install-local.ps1`.

## What must be running

| Service | Needed for | Required? |
|---|---|---|
| `larpify-navidrome` (:4533) | Playing anything; your library | **Yes** |
| `larpify-ytm-recs` (:4610) | Search, radio, mixes, downloads, Download MP3, artist pictures | **Yes** |
| `larpify-lidarr` (:8686), `larpify-prowlarr` (:9697) | Whole-album requests | Optional |
| `larpify-deluged`, `larpify-deluge-web` (:8113) | Torrent downloads for Lidarr | Optional |
| slskd | Soulseek downloads | Optional |

Check them on the server (admin PowerShell): `Get-Service larpify-*`. Start one with `Start-Service <name>`. All are set
to start automatically with Windows, so the server only needs to be switched on and on the network.

## Using it

See **[ENDPOINTS.md](ENDPOINTS.md)** for every endpoint. The main ones:

| Call | Does |
|---|---|
| `GET :4610/radio?video_id=&n=10`, `GET :4610/radio/more?session_id=` | Endless radio from a song. The returned songs start downloading straight away. |
| `POST :4610/download {"video_id"}` / `POST :4610/download/queue {"video_ids":[...]}` | Download songs into the library. A single song jumps ahead of radio downloads (`priority: "now"`). |
| `GET :4610/downloads/{job_id}` | Progress. An item is `done` or `skipped` once Navidrome has it; use its `navidrome_id` to stream. |
| `GET :4610/downloadsong?video_id=` | The song as an MP3 file with tags and cover, to save on your device. Downloads it first if needed. |
| `GET :4610/artist/image?name=` | `{name, genius_id, image_url, header_image_url, url}` from Genius. Cached for 30 days. |
| `GET :4533/rest/stream.view?id=<navidrome_id>` | Play a song from your library (Subsonic auth). |

Files are saved as `<music>\Album Artist\Album (Year)\NN - Title.opus` with tags and `cover.jpg`. Music videos are
swapped for the official album version of the song when YouTube Music has one.

## Troubleshooting

| Problem | Fix |
|---|---|
| A service is stuck in "Stopping" | NSSM services can hang in StopPending. From admin PowerShell: `taskkill /F /T /PID <pid>` (find it with `Get-CimInstance Win32_Service -Filter "Name='larpify-ytm-recs'"`), then `Start-Service <name>`. |
| Other devices can't connect | The network must be **Private** (`Get-NetConnectionProfile`). Check the firewall rules named `Larpify*`, and that the server's IP hasn't changed. |
| `AUTH_EXPIRED` / personal mixes missing | Your YouTube Music session ended: make a new `browser.json` (step 3). |
| Genius calls return `LOGIN_NOT_CONFIGURED` or `AUTH_EXPIRED` | `GENIUS_ACCESS_TOKEN` is missing from `ytm-recs\.env` or was revoked. Generate a new one and restart the service. |
| Downloads fail with "Sign in to confirm you're not a bot" | YouTube wants cookies for yt-dlp on this server. Downloads (and Download MP3 for new songs) fail until it gets them. |
| Downloads fail | Check `<Root>\logs\larpify-ytm-recs.log`. YouTube changes often: update yt-dlp in the venv (`pip install -U yt-dlp`) and restart. |
| Ports clash with another program | Change them in `config.psd1` and `ytm-recs\config.toml`, then re-run the installer. |

Logs for every service are in `<Root>\logs`.

## Security

- Never commit `ytm-recs\config.toml`, `ytm-recs\.env`, `browser.json`, `oauth.json` or `secrets.json`. They are in
  `.gitignore`. Use the `*.example` files as templates.
- The services have no login of their own beyond Navidrome and Deluge. Keep them on your home network only. Don't
  port-forward them to the internet.

## Uninstall

Right-click `uninstall.ps1` → **Run with PowerShell** as admin. It asks before each removal; deleting your music
requires typing `DELETE`. Remove the ytm-recs service with `nssm remove larpify-ytm-recs confirm` (admin).
