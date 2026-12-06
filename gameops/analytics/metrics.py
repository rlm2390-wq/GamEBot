"""Profit-calculator metrics per asset, stored every run in the `metrics` table:
24h / 7d / 30d gain, 24h and 7d moving averages, 7-day volatility, 7-day high and low.
"""
from __future__ import annotations

import math
import statistics

from ..core.db import DB

DAY = 86400


def compute(db: DB, ts: int) -> list[dict]:
    rows = []
    for a in db.latest():
        if a["category"] == "fee" or a["ts"] < ts - 6 * 3600:
            continue
        now_p = a["price_usd"] if a["price_usd"] is not None else a["price"]
        if not now_p:
            continue

        def gain(days):
            p = db.price_at(a["market"], a["item_id"], ts - days * DAY)
            return (now_p - p) / p * 100 if p else None

        wk = db.prices_since(a["market"], a["item_id"], ts - 7 * DAY)
        day = db.prices_since(a["market"], a["item_id"], ts - DAY)
        rets = [math.log(wk[i] / wk[i - 1]) for i in range(1, len(wk)) if wk[i - 1] > 0 and wk[i] > 0]
        # Volatility: std-dev of poll-to-poll log returns, scaled to a daily % (assumes ~even polling).
        per_day = len(wk) / 7 if wk else 0
        vol = statistics.pstdev(rets) * math.sqrt(per_day) * 100 if len(rets) > 2 and per_day else None
        rows.append({"asset_id": a["id"], "timestamp": ts, "gain_24h": gain(1), "gain_7d": gain(7), "gain_30d": gain(30),
                     "ma_24h": statistics.fmean(day) if day else None, "ma_7d": statistics.fmean(wk) if wk else None,
                     "volatility_7d": vol, "high_7d": max(wk) if wk else None, "low_7d": min(wk) if wk else None})
    return rows
