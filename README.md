# Larpify server installer (Phase 1)

Copy this `server\` folder (and, once Phase 2 is done, `gateway\` next to it) onto the server laptop.

1. Edit `config.psd1`. Optional: add Soulseek credentials and set `ServerIP`.
2. Double-click `install.cmd` and accept the UAC prompt. You can run it again at any time.
3. Read the summary at the end. It lists URLs, passwords and any manual steps left.

Log: `D:\media\logs\install.log`. Secrets: `D:\media\config\secrets.json` (only SYSTEM and Administrators can read it).

## What it does
| Step | Detail |
|---|---|
| Packages (winget) | `yt-dlp.yt-dlp`, `Gyan.FFmpeg`, `NSSM.NSSM`, `Python.Python.3.12`, `DelugeTeam.Deluge`, `AcoustID.Chromaprint` (fpcalc for the Gateway) |
| Lidarr | `https://lidarr.servarr.com/v1/update/<branch>/updatefile?os=windows&runtime=netcore&arch=x64`. The `plugins` build currently returns 404 because its Azure artifact expired. The installer then uses `develop`, which includes plugin support. |
| Prowlarr | same endpoint, `master` |
| Navidrome / slskd | GitHub `releases/latest`, assets `navidrome_*_windows_amd64.zip`, `slskd-*-win-x64.zip` |
| Services (NSSM, auto-start, 10 MB log rotation) | `larpify-deluged`, `larpify-deluge-web`, `larpify-lidarr`, `larpify-prowlarr`, `larpify-navidrome`, `larpify-slskd` (when configured), `larpify-gateway` (after Phase 2) |
| Wiring | Lidarr root folder plus Deluge client (category `music`); Tubifarry through the `InstallPlugin` command; Prowlarr→Lidarr full sync; Navidrome admin through `/auth/createAdmin`; Deluge download dir and Label plugin through `deluge-console`, and the web password changed through JSON-RPC |
| System | Sleep and hibernate off, closing the lid does nothing, firewall open on the Private profile for the local subnet only, Defender excludes `D:\media\data` |
| Daily task 04:00 | `yt-dlp -U`; `pip install -U yt-dlp ytmusicapi` in the Gateway venv. Other Gateway dependencies stay pinned on purpose. |

## Uninstall
Right-click `uninstall.ps1` and choose **Run with PowerShell** as admin. It asks before each removal. Deleting media needs you to type `DELETE`.
