"""CLI: python -m ytm_recs {login,logout,status,radio,home,selftest,serve,update} [--config PATH]"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import time

from .config import load_config
from .errors import ApiError, setup_logging


def _print(obj) -> None:
    print(json.dumps(obj, indent=1, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="python -m ytm_recs")
    p.add_argument("--config", help="path to config.toml (default: $YTM_RECS_CONFIG or ./config.toml)")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("login", help="OAuth device login (needs client_id/client_secret in config)")
    sub.add_parser("logout", help="delete oauth.json")
    sub.add_parser("status", help="show auth status")
    rp = sub.add_parser("radio", help="radio from a videoId")
    rp.add_argument("video_id")
    rp.add_argument("-n", type=int, default=20)
    rp.add_argument("--more", type=int, default=0, help="also fetch N more via continuation")
    sub.add_parser("home", help="home feed shelves")
    sub.add_parser("selftest", help="call every feature once and report what works")
    dp = sub.add_parser("download", help="download a track/album/playlist into the music library and wait")
    dp.add_argument("source", help="videoId, album id (MPRE.../OLAK5uy_...) or playlist id")
    sub.add_parser("serve", help="run the HTTP API")
    sub.add_parser("update", help="pip install -U ytmusicapi, then run selftest")
    a = p.parse_args(argv)

    setup_logging()
    cfg = load_config(a.config)

    if a.cmd == "update":
        rc = subprocess.call([sys.executable, "-m", "pip", "install", "-U", "--disable-pip-version-check",
                              "ytmusicapi"])
        if rc != 0:
            return rc
        return subprocess.call([sys.executable, "-m", "ytm_recs"] + (["--config", a.config] if a.config else [])
                               + ["selftest"])

    if a.cmd == "serve":
        import uvicorn
        from .api import create_app
        uvicorn.run(create_app(cfg), host=cfg.host, port=cfg.port, log_config=None)
        return 0

    from .service import Recs
    if a.cmd == "login":
        from .auth import AuthManager
        auth = AuthManager(cfg)
        try:
            code = auth.start_login()
        except ApiError as e:
            print(f"ERROR {e.code}: {e.message}", file=sys.stderr)
            return 2
        print(f"\nOpen {code['verification_url']} and enter the code:  {code['user_code']}\n"
              f"Waiting for approval (expires in {code['expires_in'] // 60} min, Ctrl-C to abort)...")
        while True:
            time.sleep(code["interval"])
            r = auth.poll_login()
            if r["status"] == "done":
                cfg.auth_mode = "oauth"
                auth2 = AuthManager(cfg)
                auth2.build()
                if auth2.active_mode == "oauth":
                    print(f"Logged in as {auth2.account_name}. Token saved to {cfg.oauth_path}")
                    if load_config(a.config).auth_mode != "oauth":
                        print("Note: set [auth] mode = \"oauth\" in config.toml so the service uses it.")
                    return 0
                print(f"Token saved, but it does not work: {auth2.last_error}", file=sys.stderr)
                return 1
            if r["status"] == "error":
                print(f"Login failed: {r['message']}", file=sys.stderr)
                return 1

    recs = Recs(cfg)
    try:
        if a.cmd == "logout":
            recs.logout()
            print("Logged out (oauth.json deleted).")
        elif a.cmd == "status":
            _print(recs.auth_status())
        elif a.cmd == "radio":
            r = recs.radio(a.video_id, a.n)
            tracks = r["tracks"]
            if a.more:
                tracks += recs.radio_more(r["session_id"], a.more)["tracks"]
            for i, t in enumerate(tracks, 1):
                print(f"{i:3}. {t['video_id']}  {', '.join(t['artists'])} - {t['title']}  ({t['duration_s']}s)")
            print(f"session {r['session_id']}, continuation={r['continuation']}")
        elif a.cmd == "home":
            for sh in recs.home():
                print(f"\n## {sh['shelf_title']}")
                for it in sh["items"][:8]:
                    if it.get("kind") == "track":
                        print(f"  track     {it['video_id']}  {', '.join(it['artists'])} - {it['title']}")
                    else:
                        print(f"  {it['kind']:<9} {it['id']}  {it['title']}")
        elif a.cmd == "download":
            job = recs.download(a.source)
            print(f"job {job['job_id']}: {len(job['items'])} track(s) ({job['kind']})")
            shown: set = set()
            while True:
                j = recs.download_job(job["job_id"])
                for it in j["items"]:
                    key = (it["video_id"], it["state"])
                    if it["state"] in ("done", "skipped", "failed") and key not in shown:
                        shown.add(key)
                        print(f"  {it['state']:<8} {it['title']}  {it['path'] or it['error'] or ''}")
                if j["state"] == "finished":
                    time.sleep(1)  # let the post-download Navidrome scan hook run
                    return 1 if j["counts"].get("failed") else 0
                time.sleep(2)
        elif a.cmd == "selftest":
            res = recs.selftest()
            for c in res:
                mark = {True: "OK  ", False: "FAIL", None: "SKIP"}[c["ok"]]
                if c["ok"] is None and c["detail"].startswith("not working"):
                    mark = "WARN"
                print(f"{mark} {c['check']:<28} {c['detail']}")
            return 1 if any(c["ok"] is False for c in res) else 0
    except ApiError as e:
        print(f"ERROR {e.code}: {e.message}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
