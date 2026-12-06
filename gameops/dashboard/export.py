"""Builds the JSON the dashboard reads, and a standalone HTML snapshot."""
from __future__ import annotations

import json
import time
from pathlib import Path

from ..analytics import profit
from ..analytics.alert_engine import use_usd
from ..core.scheduler import labels
from ..core.db import DB

WEB = Path(__file__).parent / "web" / "index.html"
MAX_POINTS = 240


def _thin(rows: list, n: int = MAX_POINTS) -> list:
    if len(rows) <= n:
        return rows
    step = len(rows) / n
    out = [rows[int(i * step)] for i in range(n)]
    out[-1] = rows[-1]
    return out


def build(db: DB, cfg: dict, days: float = 30, demo: bool = False) -> dict:
    now = db.max_ts() or int(time.time())
    mets = db.latest_metrics()
    since = now - int(days * 86400)
    items = []
    for r in db.latest():
        hist = db.history(r["market"], r["item_id"], since=since)
        usd = use_usd(r["price_usd"], r["currency"])
        series = [[h["ts"], h["buy_usd"] if usd else h["buy"], h["sell_usd"] if usd else h["sell"]] for h in hist]
        items.append({"market": r["market"], "item_id": r["item_id"], "name": r["name"], "category": r["category"],
                      "currency": r["currency"], "usd": usd, "ts": r["ts"],
                      "buy": r["buy"], "sell": r["sell"], "volume": r["volume"], "source": r["source"],
                      "buy_usd": r["buy_usd"], "sell_usd": r["sell_usd"], "price_usd": r["price_usd"],
                      "metrics": {k: v for k, v in dict(mets.get(r["id"], {})).items() if k not in ("id", "asset_id")},
                      "series": _thin(series)})
    scan = profit.scan(db, cfg, now)
    cards = profit.scorecards(db, cfg, scan, now)
    alerts = [dict(a) for a in db.recent_alerts(since=since, limit=300)]
    bal = [dict(b) for b in db.latest_balances()]
    totals = [[t["ts"], t["usd"]] for t in db.balance_totals(since)]
    runs = [dict(r) for r in db.last_runs()]
    mk = sorted({i["market"] for i in items})
    return {"generated": now, "demo": demo, "markets": [{"name": m, "label": labels(cfg).get(m, m)} for m in mk],
            "items": items, "scan": scan, "scorecards": cards, "alerts": alerts, "wallets": {"latest": bal, "totals": _thin(totals)},
            "runs": runs}


def standalone_html(data: dict) -> str:
    html = WEB.read_text()
    blob = json.dumps(data, separators=(",", ":")).replace("</", "<\\/")
    return html.replace("<script id=\"embedded-data\" type=\"application/json\">null</script>",
                        f"<script id=\"embedded-data\" type=\"application/json\">{blob}</script>")
