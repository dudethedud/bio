from __future__ import annotations

import argparse
import logging
from datetime import datetime

from .config import load_config
from .db import Store
from .publishers import PLATFORMS
from .scheduler import Engine, platform_due


def _engine(args, need_source: bool = True) -> Engine:
    cfg = load_config(args.config)
    store = Store(cfg["database"])
    source = None
    if need_source:
        from .sources import build_sources
        source = build_sources(cfg, store)
    return Engine(cfg, store, source=source, dry_run=args.dry_run)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="autoposter", description="Bluesky, an inbox folder, Discord or Reddit -> X, Shorts, Reels, Facebook, TikTok")
    ap.add_argument("-c", "--config", help="config file (default: config.yaml)")
    ap.add_argument("--dry-run", action="store_true", help="download/convert but don't upload anything")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run forever: harvest + post on schedule")
    r.add_argument("--dashboard", action="store_true", help="also serve the web dashboard")
    d = sub.add_parser("dashboard", help="serve only the web dashboard")
    d.add_argument("--host")
    d.add_argument("--port", type=int)
    sub.add_parser("tick", help="one harvest + posting cycle (use from cron)")
    sub.add_parser("harvest", help="only fetch new posts (Bluesky, inbox, Discord, Reddit) into the queue")
    p = sub.add_parser("post", help="post right now to one platform, ignoring the schedule")
    p.add_argument("platform", choices=PLATFORMS)
    p.add_argument("--post-id", help="specific post id from `status` or the dashboard (must be queued already)")
    sub.add_parser("status", help="show queue and recent posts")
    a = sub.add_parser("auth", help="one-time OAuth setup")
    a.add_argument("service", choices=["youtube", "tiktok"])
    a.add_argument("--port", type=int, default=8080, help="youtube: local port for the login redirect")
    a.add_argument("--mode", choices=["drafts", "direct"], help="tiktok: drafts (video.upload) or direct")
    a.add_argument("--code", help="tiktok: the code from the callback page (otherwise you're asked)")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    if args.cmd == "auth":
        if args.service == "tiktok":
            from .config import platform_caption_cfg
            from .publishers.tiktok import authorize as tiktok_authorize
            mode = args.mode or platform_caption_cfg(load_config(args.config), "tiktok").get("mode", "drafts")
            print("Saved TikTok login to", tiktok_authorize(mode, code=args.code))
            return 0
        from .publishers.youtube import authorize
        print("Saved token to", authorize(args.port))
        return 0
    if args.cmd == "dashboard":
        from .dashboard import serve
        serve(load_config(args.config), args.host, args.port)
        return 0
    if args.cmd == "status":
        eng = _engine(args, need_source=False)
        print(f"Queue: {eng.store.queue_size()} posts")
        for plat in PLATFORMS:
            due, why = platform_due(eng.store, plat, eng.cfg["schedule"]["platforms"].get(plat, {}))
            print(f"  {plat:<10} {why}")
        print("\nRecent:")
        for r in eng.store.recent_publications():
            when = datetime.fromtimestamp(r["updated_at"]).strftime("%Y-%m-%d %H:%M")
            extra = r["remote_url"] or r["remote_id"] or (r["error"] or "")[:80]
            print(f"  {when} {r['platform']:<10} {r['status']:<6} {(r['title'] or '')[:50]!r} {extra}")
        return 0
    if args.cmd == "post":
        eng = _engine(args, need_source=args.post_id is None)
        if args.post_id:
            post = eng.store.get_post(args.post_id)
            if not post:
                print("Unknown post id; run `harvest` first")
                return 1
            return 0 if eng.post_to(args.platform, post) == "ok" else 1
        eng.harvest()
        return 0 if eng.post_next(args.platform) else 1

    eng = _engine(args)
    if args.cmd == "harvest":
        eng.harvest()
    elif args.cmd == "tick":
        eng.tick()
    elif args.cmd == "run":
        if args.dashboard:
            from .dashboard import serve
            serve(eng.cfg, block=False)
        eng.run_forever()
    return 0
