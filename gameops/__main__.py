"""GameOps command line.

  python -m gameops collect            # one cycle now
  python -m gameops run                # every interval_minutes (default 15), forever
  python -m gameops serve              # dashboard at http://127.0.0.1:8050
  python -m gameops export out.html    # standalone dashboard snapshot (one file)
  python -m gameops demo               # build demo.db with SIMULATED data, then: serve --db demo.db
  python -m gameops test-alert         # send one test alert to Discord (and email if enabled)
  python -m gameops bot                # Discord bot: !topmovers !biggestdrop !price <name> !worth !opps
  python -m gameops scan               # print opportunities + worth-it scorecards
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .analytics import profit
from .core import config as config_mod
from .core import demo
from .core import scheduler as collector
from .core.db import DB
from .core.models import Alert
from .dashboard import export
from .notifications import dispatch


def main(argv=None):
    ap = argparse.ArgumentParser(prog="gameops", description="Read-only market monitor for game economies.")
    ap.add_argument("-c", "--config", default=os.environ.get("GAMEOPS_CONFIG", "config.toml"))
    ap.add_argument("--db", help="override the database file")
    ap.add_argument("-v", "--verbose", action="store_true")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("collect")
    sub.add_parser("run")
    s = sub.add_parser("serve"); s.add_argument("--port", type=int, default=8050); s.add_argument("--host", default="127.0.0.1")
    e = sub.add_parser("export"); e.add_argument("out"); e.add_argument("--days", type=float, default=30)
    d = sub.add_parser("demo"); d.add_argument("--days", type=int, default=14)
    sub.add_parser("test-alert")
    sub.add_parser("bot")
    sub.add_parser("scan")
    args = ap.parse_args(argv)

    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s", datefmt="%H:%M:%S")
    cfg = config_mod.load(args.config if Path(args.config).exists() else None)
    if args.cmd == "demo":
        cfg["core"]["database"] = args.db or str(Path(cfg["_config_dir"]) / "demo.db")
        if Path(cfg["core"]["database"]).exists():
            Path(cfg["core"]["database"]).unlink()
    elif args.db:
        cfg["core"]["database"] = args.db
    db = DB(cfg["core"]["database"])
    is_demo = Path(cfg["core"]["database"]).name.startswith("demo")
    if is_demo and not cfg.get("recipes"):
        cfg["recipes"] = demo.DEMO_RECIPES

    if args.cmd == "collect":
        print(json.dumps(collector.run_once(cfg, db)))
    elif args.cmd == "run":
        collector.run_forever(cfg, db)
    elif args.cmd == "demo":
        n = demo.build(db, cfg, days=args.days)
        print(f"demo.db: {n} simulated polls. Now run:  python -m gameops --db {cfg['core']['database']} serve")
    elif args.cmd == "export":
        Path(args.out).write_text(export.standalone_html(export.build(db, cfg, args.days, demo=is_demo)))
        print(f"wrote {args.out}")
    elif args.cmd == "scan":
        now = db.max_ts() or int(time.time())
        res = profit.scan(db, cfg, now)
        print(json.dumps({"scorecards": profit.scorecards(db, cfg, res, now),
                          "top_spreads": res["spreads"][:5], "crafts": res["crafts"][:5], "dips": res["dips"][:5]},
                         indent=2, default=str))
    elif args.cmd == "test-alert":
        if not cfg["discord"].get("webhook_url") and not cfg["email"].get("enabled"):
            sys.exit("No channel set. Put a webhook in config.toml [discord] webhook_url (or GAMEOPS_DISCORD_WEBHOOK).")
        a = Alert("test", "critical", "gods_unchained", "test", "GameOps test alert",
                  "Card: Demogorgon\nPrice change: +24%\nCurrent price: $140")
        cfg["discord"]["min_severity"] = cfg["email"]["min_severity"] = "info"
        print(dispatch(cfg, db, [(db.add_alert(a), a)], collector.labels(cfg)))
    elif args.cmd == "bot":
        from .notifications import discord_bot
        discord_bot.run(cfg["core"]["database"], cfg)
    elif args.cmd == "serve":
        serve(db, cfg, args.host, args.port, is_demo)


def serve(db: DB, cfg: dict, host: str, port: int, is_demo: bool):
    page = export.WEB

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            if self.path.startswith("/api/data"):
                days = 30.0
                if "days=" in self.path:
                    try:
                        days = float(self.path.split("days=")[1].split("&")[0])
                    except ValueError:
                        pass
                local = DB(cfg["core"]["database"])     # own connection per request thread
                try:
                    data = export.build(local, cfg, days, demo=is_demo)
                finally:
                    local.close()
                self._send(200, json.dumps(data, default=str).encode(), "application/json")
            elif self.path in ("/", "/index.html"):
                self._send(200, page.read_bytes(), "text/html; charset=utf-8")
            else:
                self._send(404, b"not found", "text/plain")

    print(f"GameOps dashboard: http://{host}:{port}  (Ctrl+C to stop)")
    ThreadingHTTPServer((host, port), H).serve_forever()


if __name__ == "__main__":
    main()
