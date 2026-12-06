"""SIMULATED data so you can see the dashboard before real data accumulates.

Writes to a separate database (demo.db by default). Nothing here is a real price.
Item names are illustrative; recipes are made up.
"""
from __future__ import annotations

import math
import random
import time

from ..analytics import alert_engine as alerts, metrics, profit
from .db import DB
from .models import Balance, Quote

DEMO_ITEMS = [
    # market, item_id, name, category, currency, start price, usd per unit, daily vol, spread
    ("gods_unchained", "token:GODS", "GODS token", "token", "USD", 0.11, 1.0, 0.05, None),
    ("gods_unchained", "card:demo-1", "Example Legendary (Meteorite)", "card", "IMX", 42.0, 0.55, 0.06, 0.12),
    ("gods_unchained", "card:demo-2", "Example Epic (Shadow)", "card", "IMX", 3.2, 0.55, 0.08, 0.20),
    ("gods_unchained", "card:demo-3", "Example Rare (Gold)", "card", "IMX", 0.85, 0.55, 0.07, 0.25),
    ("axie", "token:AXS", "AXS token", "token", "USD", 2.4, 1.0, 0.04, None),
    ("axie", "token:SLP", "SLP token", "token", "USD", 0.0011, 1.0, 0.05, None),
    ("axie", "floor:all", "Axie floor (any)", "nft", "WETH", 0.0011, 3100, 0.05, None),
    ("axie", "Material:demo", "Example material", "item", "WETH", 0.00004, 3100, 0.07, None),
    ("pixels", "token:PIXEL", "PIXEL token", "token", "USD", 0.0022, 1.0, 0.06, None),
    ("pixels", "popberry", "Popberry", "resource", "COINS", 85, 1.1 / 5e6, 0.05, 0.10),
    ("pixels", "popberry_seed", "Popberry Seeds", "resource", "COINS", 12, 1.1 / 5e6, 0.05, 0.10),
    ("pixels", "popberry_loaf", "Popberry Loaf", "resource", "COINS", 520, 1.1 / 5e6, 0.07, 0.14),
    ("pixels", "wood", "Wood", "resource", "COINS", 40, 1.1 / 5e6, 0.04, 0.08),
    ("pixels", "plank", "Plank", "resource", "COINS", 150, 1.1 / 5e6, 0.05, 0.10),
    ("chain_fees", "ronin:marketplace_trade", "ronin marketplace trade fee", "fee", "RON", 0.005, 0.45, 0.02, None),
]

DEMO_RECIPES = [  # made up for the demo
    {"name": "Popberry Loaf (demo)", "market": "pixels", "minutes": 30, "fee_pct": 2,
     "inputs": [{"item": "popberry", "qty": 4}, {"item": "wood", "qty": 2}], "output": {"item": "popberry_loaf", "qty": 1}},
    {"name": "Plank (demo)", "market": "pixels", "minutes": 10, "fee_pct": 2,
     "inputs": [{"item": "wood", "qty": 3}], "output": {"item": "plank", "qty": 1}},
]


def build(db: DB, cfg: dict, days: int = 14, step_min: int = 15, seed: int = 7) -> int:
    rng = random.Random(seed)
    cfg = {**cfg, "recipes": cfg.get("recipes") or DEMO_RECIPES}
    now = int(time.time()) // 900 * 900
    steps = days * 24 * 60 // step_min
    state = {it[1]: it[5] for it in DEMO_ITEMS}
    for k in range(steps + 1):
        ts = now - (steps - k) * step_min * 60
        quotes = []
        hour = time.gmtime(ts).tm_hour
        for market, iid, name, cat, cur, _p0, rate, vol, spread in DEMO_ITEMS:
            sd = vol / math.sqrt(24 * 60 / step_min)
            shock = rng.gauss(0, sd)
            if rng.random() < 0.0015:                       # rare jump
                shock += rng.choice([-1, 1]) * rng.uniform(0.12, 0.3)
            if market == "pixels" and hour in (18, 19):      # evening demand bump
                shock += 0.002
            state[iid] *= math.exp(shock)
            buy = state[iid]
            sell = None
            if spread:
                sp = spread * rng.uniform(0.6, 1.4)
                sell = buy * (1 - sp) if rng.random() > 0.01 else buy * (1 + rng.uniform(0.15, 0.3))
            quotes.append(Quote(market=market, item_id=iid, name=name, currency=cur, buy=buy, sell=sell,
                                volume=round(rng.uniform(5, 400)), usd_rate=rate, category=cat,
                                source="demo (simulated)"))
        if k > 96:
            for a in alerts.detect_changes(db, quotes, cfg, ts):
                db.add_alert(a, ts)
        db.add_quotes(quotes, ts)
        if k % 4 == 0:
            g = math.exp(rng.gauss(0, 0.01))
            db.add_balances([Balance("main", "0xDEMO", "ronin", "RON", 120 * g, 120 * g * 0.45),
                             Balance("main", "0xDEMO", "ronin", "PIXEL", 9000, 9000 * state["token:PIXEL"]),
                             Balance("main", "0xDEMO", "ronin", "AXS", 14, 14 * state["token:AXS"]),
                             Balance("gu", "0xDEMO2", "immutable_zkevm", "GODS", 800, 800 * state["token:GODS"])], ts)
        if k > 96 and k % 8 == 0:
            db.add_metrics(metrics.compute(db, ts))
            res = profit.scan(db, cfg, ts)
            for a in profit.opportunity_alerts(db, res, cfg, ts):
                db.add_alert(a, ts)
        for p in ("gods_unchained", "axie", "pixels", "chain_fees"):
            if k == steps:
                db.log_run(p, True, sum(1 for q in quotes if q.market == p), "simulated", ts)
    return steps + 1
