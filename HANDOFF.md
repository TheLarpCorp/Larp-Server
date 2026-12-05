# Handoff: session history (2026-12-04)

The full original spec is the project brief: Phase 1 server installer, Phase 2 Gateway (FastAPI), Phase 3 Tauri desktop app. See CLAUDE.md for architecture, ports, verified facts and rules.

## Status
- **Phase 1 (server\\): DONE on the laptop** (Win10 19045, LAN IP <server-ip>, root `D:\media`). Installer reached SUMMARY at 13:44 on 2026-12-04.
- **Phase 2 / 3**: not started.

## Verified after the install (run by hand, not just the installer's word)
- Navidrome 0.65.0: `/auth/login` admin/<your-password> OK (isAdmin); Subsonic `/rest/ping.view` status ok, openSubsonic true.
- Deluge web :8113 `auth.login` true, `web.connected` true (daemon :58847).
- Lidarr 3.2.1.5196 develop: root folder `D:\media\data\music`, client Deluge, plugin Tubifarry. Prowlarr 3.1.0.5799: Lidarr app linked (full sync).
- Ports 4533/8686/9697/8113 reachable on <server-ip>. Firewall, power, Defender exclusion and the 04:00 daily task were reported OK by the installer.
- Passwords come from config.psd1 (DelugeWebPassword, NavidromeAdminPassword = <your-password>). API keys: `D:\media\config\{lidarr,prowlarr}\config.xml` and secrets.json (admin-only).

## Bugs fixed on the way (all in install.ps1)
1. `$p` in the Prowlarr download overwrote `$P` (ports; PowerShell names ignore case), so deluged got `-p` with no value.
2. deluged/deluge-web on Windows do not accept `-d`; removed.
3. Every NSSM service hangs in StopPending on stop: `Stop-ServiceHard` kills it after 30 s.
4. Port clash with the pre-existing MediaStack (Prowlarr 9696, Deluge 8112/58846): moved to 9697 / 8113 / 58847. Health checks had passed against the other apps.
5. deluge-web never writes web.conf if killed: installer creates a minimal one; hostlist.conf is repointed to the daemon port.
6. `$DelugeCfg` was only set inside the services step.
7. PS 5.1 Invoke-RestMethod returns a JSON array as one item: Invoke-Arr assigns before returning.
8. Servarr schema items can omit `name` and field `value`: set with Add-Member -Force.

## Still untested / manual
- Tubifarry YouTube download client (needs cookies), Prowlarr indexers (none added), slskd (no Soulseek credentials), Last.fm/ListenBrainz.
- Old `C:\media` from earlier runs is still on disk and can be deleted.

## ytm-recs (server\ytm-recs, port 4610), built 2026-12-04
YouTube Music recommendations via ytmusicapi 1.12.4 (radio with real continuation, home, moods, mixes, search, played/skip rules, rate). 35 unit tests pass; anonymous selftest and API run all OK. Sign-in: OAuth client created and login approved, but YouTube Music returns HTTP 400 to all music calls with OAuth tokens. Switched config.toml to mode = "browser"; browser.json (cookie-based,  is at D:\media\config\ytm-recs\ (ACL-restricted). Signed-in selftest: everything OK incl. 8 personal mixes; get_history fails inside ytmusicapi 1.12.4 (optional check, nothing depends on it). Not run: /rate and add-to-history (would change the real account). NSSM service `larpify-ytm-recs` installed via ytm-recs\install-service.ps1 (auto start, log D:\media\logs\larpify-ytm-recs.log, firewall TCP 4610 Private/LocalSubnet); selftest over http://<server-ip>:4610 all OK. The Gateway (Phase 2) should use it as its "remote"/next-song source. See ytm-recs\README.md.

## Tubifarry YouTube in Lidarr: crashes Lidarr (2026-12-04)
YouTube indexer (id 1) and YoutubeClient (id 2, downloadPath D:\media\data\youtube) were added; search works (11 releases for Daft Punk). Every grab ("Report sent to YouTube") kills Lidarr.Console.exe with 0xc0000374 (heap corruption in ntdll), with reEncode 1 and 0 alike, reproduced 2x. Likely Tubifarry 2.4.0 (plugins branch) vs Lidarr develop 3.2.1: UNVERIFIED. Both are now DISABLED. NSSM then hangs in StopPending; recovery = elevated taskkill of the nssm PID + Start-Service.
Test leftovers: artist Daft Punk (id 1) in Lidarr, album Random Access Memories monitored.
yt-dlp 2026.11.23 itself works: real download of a track gave a tagged .opus (429.5 s) with cover.

## YouTube downloader in ytm-recs (replaces Tubifarry), 2026-12-04
POST /download {video_id|album_id|playlist_id} -> yt-dlp 2026.11.23 (py pkg, node.exe JS runtime) -> mutagen tags + cover -> D:\media\data\music\Artist\Album (Year)\NN - Title.opus -> Navidrome startScan. Tested: album Homework (16 tracks, 209 s, 63 MB Opus about 135 kbps) shows in Navidrome with year, track numbers and cover; repeat and alternate-videoId requests are skipped. 55 unit tests pass. Service restarted with the new code; HTTP download tested over <server-ip>:4610. Not tested: playlist downloads, m4a tagging on real files, a failing yt-dlp download.

## Next
Phase 2: Gateway (FastAPI, port 4600). Ask at most one question per phase.

## Downloader fixes (2026-12-04, later)
Music videos without an album are now resolved to the official song via a songs search (same normalised title and shared artist); otherwise tagged as a one-track release (album = song name; 'Artist - Title' uploads get the real artist). Requested and downloaded videoIds both map to the file. yt-dlp retries 3x (5 s, 15 s). Video items are planned in the worker, so submit returns at once. New POST /download/queue {video_ids}; /radio and /radio/more auto-queue their tracks ([download] auto_download_radio, default true). 60 tests pass. The 4 old Singles files were deleted and re-downloaded with correct albums; radio prefetch was checked over <server-ip>:4610.
Later: items now pass through 'importing' and become 'done' only once Navidrome search3 finds them (title+album; Navidrome's song path omits the year folder), with navidrome_id in the job JSON; 90 s timeout, then done with an error note. Tested live: done about 2 s after the file landed.
Later: skipped items get title/artists/album/track_number from file tags (DB fallback) and navidrome_id from table navidrome(video_id, song_id) in downloads.sqlite3, else a search3 lookup; the 'not imported' error now appears only after the real 90 s timeout. Job field priority ('now'|'normal'; default 'now' for 1-song jobs): the scheduler picks items one at a time, from 'now' jobs first. 63 tests pass; both live checks passed.

## Genius artist pictures (2026-12-05)
GET /artist/image?name= (ytm_recs/genius.py): Genius /search, artist matched by normalised name among primary and featured artists (the first hit is often another artist's song), cached in genius.sqlite3. Keys in ytm-recs/.env (git-ignored, ACL admin+SYSTEM+owner), loaded by config.load_env; env vars override. Tested live: Juice WRLD, Dua Lipa, 24kGoldn, Daft Punk OK; unknown name 404. 66 tests pass. Root README rewritten as a full setup guide.

## GET /downloadsong (2026-12-05)
ytm_recs/mp3.py: library file (Opus/M4A) -> ffmpeg libmp3lame -q:a 0 -> ID3v2.3 tags + cover (mutagen) -> cached in <temp_dir>/mp3 for 1 day. Songs not in the library are downloaded first with priority now (waits up to 300 s). Tested live: Levitating (in library, cached, 0.03 s via curl), Mr. Brightside (not in library: 18 s, 242 kbps, tags and cover OK, now in library), bad id 502. 68 tests pass.
