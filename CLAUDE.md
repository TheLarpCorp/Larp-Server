# Larpify — personal LAN music streaming

**Read HANDOFF.md first**: current status, debugging history, and next steps.

## Architecture
Server laptop (Win10, native services through NSSM, no Docker/WSL, LAN only):
Prowlarr → Lidarr (plugins/develop branch + Tubifarry) → Deluge / slskd / yt-dlp → `D:\media\data\music` → Navidrome (Subsonic).
Gateway (Python 3.12 FastAPI, port 4600) merges Navidrome and YouTube Music for the desktop app (Tauri 2, Phase 3).

## Ports
Lidarr 8686 · Prowlarr 9697 · Navidrome 4533 · Deluge web 8113 / daemon 58847 · slskd 5030 (peer 50300) · Gateway 4600 · ytm-recs 4610
(9696, 8112 and 58846 belong to a separate, pre-existing media setup on this laptop: C:\ProgramData\Prowlarr and D:\Deluge with HKCU Run "MediaStack-Deluge". Do not touch or reuse them.)

## Folder layout (one NTFS volume, so imports are hardlinks)
```
D:\media\data\{torrents\music, slskd\complete, slskd\incomplete, ondemand\cache, music}
D:\media\config\<app>, config\secrets.json
D:\media\apps\<app>, D:\media\logs
```
Repo: `server\` (Phase 1 installer), `gateway\` (Phase 2), `desktop\` (Phase 3).

## API contract (Gateway, Phase 2)
GET /search?q= · GET /stream/{id} · GET /queue/next?after=&n=5 · POST /progress · POST /like/{id} · POST /skip/{id} · GET /events (SSE) · GET /health
Result: {id, title, artist, album, duration, art_url, source: "library"|"remote", video_id?, mbid?}

## Verified facts (2026-12-04)
- Servarr: `https://{lidarr|prowlarr}.servarr.com/v1/update/{branch}/updatefile?os=windows&runtime=netcore&arch=x64`. The Lidarr `plugins` artifact returns 404; `develop` 3.2.1 works.
- Lidarr plugin install: POST /api/v1/command {name:"InstallPlugin", githubUrl} (InstallPluginCommand.cs on develop and plugins).
- Navidrome: POST /auth/createAdmin, /ping. slskd yml keys: web.authentication.api_keys.<name>.{key,role,cidr}, soulseek.{username,password,listen_port}, directories.{incomplete,downloads}.
- winget IDs: yt-dlp.yt-dlp, Gyan.FFmpeg, NSSM.NSSM, Python.Python.3.12, DelugeTeam.Deluge, AcoustID.Chromaprint.

## Rules
- Pin every dependency version. State exact build/run commands.
- Never invent APIs, endpoints, config keys, URLs or package IDs. Verify them, or mark them UNVERIFIED and gate them behind a check with a helpful error.
- Never claim something works unless it was run. After each phase report: files written, what was run and the result, what is untested, and the shortest manual check.
- Ask at most one question per phase.
- Small, testable steps; pure functions for parsing, matching, scoring.
- Installer is idempotent, fails loudly, and stops a service that fails its health check.
