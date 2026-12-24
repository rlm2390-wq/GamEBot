"""Scheduler: one collection cycle = games → database → alert engine → metrics → scanner → notifications."""
from __future__ import annotations

import logging
import time

from ..analytics import alert_engine as alerts, metrics, profit, wallets
from ..notifications import dispatch
from .context import Context
from .db import DB
from .models import Quote
from ..games import PLUGINS, PluginError

log = logging.getLogger("gameops")


def enabled_plugins(cfg: dict):
    for name, pcfg in (cfg.get("plugins") or {}).items():
        if not pcfg.get("enabled", True):
            continue
        if name not in PLUGINS:
            log.warning("unknown plugin %r in config (known: %s)", name, ", ".join(PLUGINS))
            continue
        yield name, pcfg


def labels(cfg: dict) -> dict[str, str]:
    return {n: PLUGINS[n].label for n in PLUGINS}


def run_once(cfg: dict, db: DB, ts: int | None = None) -> dict:
    ts = ts or int(time.time())
    ctx = Context(cfg)
    ctx.db = db   # plugins may read their own history (e.g. WoW skips re-downloads)
    all_quotes: list[Quote] = []
    for name, pcfg in enabled_plugins(cfg):
        try:
            quotes = PLUGINS[name](pcfg, ctx).collect()
            # Detect unusual moves BEFORE storing, so "previous" is the prior poll.
            all_quotes += quotes
            db.log_run(name, True, len(quotes), ts=ts)
            log.info("%-15s %3d quotes", name, len(quotes))
        except (PluginError, Exception) as e:   # one broken plugin must not stop the others
            db.log_run(name, False, 0, str(e), ts=ts)
            log.error("%s failed: %s", name, e)
    new_alerts = alerts.detect_changes(db, all_quotes, cfg, ts)
    db.add_quotes(all_quotes, ts)
    if cfg.get("wallets"):
        db.add_balances(wallets.collect(cfg, ctx), ts)
    db.add_metrics(metrics.compute(db, ts))
    scan = profit.scan(db, cfg, ts)
    new_alerts += profit.opportunity_alerts(db, scan, cfg, ts)
    stored = [(db.add_alert(a, ts), a) for a in new_alerts]
    sent = dispatch(cfg, db, stored, labels(cfg))
    return {"quotes": len(all_quotes), "alerts": len(stored), "sent": sent}


def run_forever(cfg: dict, db: DB):
    """Simple built-in scheduler. Alternative: cron / Windows Task Scheduler running `python -m gameops collect`."""
    every = max(1, int(cfg["core"]["interval_minutes"])) * 60
    log.info("GameOps collecting every %d min. Ctrl+C to stop.", every // 60)
    while True:
        start = time.time()
        try:
            r = run_once(cfg, db)
            log.info("cycle done: %s", r)
        except Exception:   # keep the loop alive; the error is logged
            log.exception("cycle failed")
        time.sleep(max(5, every - (time.time() - start)))
