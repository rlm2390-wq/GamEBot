"""ROI calculator, arbitrage engine and opportunity scanner (Phase 2).

Everything is compared in USD where a rate is known, otherwise in the item's
own currency (and only against items in that same currency).
"""
from __future__ import annotations

from typing import Optional

from .alert_engine import _cooldown_ok, _fmt
from ..core.db import DB
from ..core.models import Alert

DAY = 86400


def _px(row, side: str = "price") -> Optional[float]:
    v = row[f"{side}_usd"]
    return v if v is not None else row[side]


def scan(db: DB, cfg: dict, ts: int) -> dict:
    s = cfg["scanner"]
    latest = [r for r in db.latest() if r["ts"] >= ts - 6 * 3600]   # ignore stale items
    by_key = {(r["market"], r["item_id"]): r for r in latest}
    res: dict = {"movers": [], "spreads": [], "crafts": [], "dips": [], "arbitrage": []}

    for r in latest:
        p = _px(r)
        if p is None or r["category"] == "fee":
            continue
        base = {"market": r["market"], "item_id": r["item_id"], "name": r["name"], "currency": r["currency"],
                "price": r["price"], "price_usd": r["price_usd"]}
        p24, p7 = db.price_at(r["market"], r["item_id"], ts - DAY), db.price_at(r["market"], r["item_id"], ts - 7 * DAY)
        res["movers"].append({**base, "chg_24h": (p - p24) / p24 * 100 if p24 else None,
                              "chg_7d": (p - p7) / p7 * 100 if p7 else None})
        # Spread: buy at the lowest ask, sell into the best bid (after fees).
        if r["buy"] and r["sell"]:
            fee = s["default_fee_pct"] / 100
            m = (r["sell"] * (1 - fee) - r["buy"]) / r["buy"] * 100
            res["spreads"].append({**base, "buy": r["buy"], "sell": r["sell"], "margin_pct": m})
        # Dip: well below its 7-day median (a "best buy" candidate).
        med = db.median_since(r["market"], r["item_id"], ts - 7 * DAY)
        n = len(db.prices_since(r["market"], r["item_id"], ts - 7 * DAY))
        if med and n >= 12:
            below = (med - p) / med * 100
            res["dips"].append({**base, "median_7d": med, "below_pct": below})

    # Crafting margins from recipes in config.
    for rc in cfg.get("recipes", []):
        res["crafts"].append(_craft(rc, by_key, s))

    # Cross-market arbitrage between linked items (same thing, two markets).
    for ln in cfg.get("links", []):
        a, b = by_key.get((ln["a"]["market"], ln["a"]["item"])), by_key.get((ln["b"]["market"], ln["b"]["item"]))
        if not a or not b or a["price_usd"] is None or b["price_usd"] is None:
            continue
        lo, hi = (a, b) if a["price_usd"] <= b["price_usd"] else (b, a)
        fee = ln.get("fee_pct", s["default_fee_pct"]) / 100
        m = (hi["price_usd"] * (1 - fee) - lo["price_usd"]) / lo["price_usd"] * 100
        res["arbitrage"].append({"name": ln.get("name", lo["name"]), "buy_market": lo["market"], "buy_usd": lo["price_usd"],
                                 "sell_market": hi["market"], "sell_usd": hi["price_usd"], "margin_pct": m})

    res["movers"].sort(key=lambda x: x["chg_24h"] if x["chg_24h"] is not None else 0, reverse=True)
    res["spreads"].sort(key=lambda x: x["margin_pct"], reverse=True)
    res["crafts"].sort(key=lambda x: x["margin_pct"] if x["margin_pct"] is not None else -1e9, reverse=True)
    res["dips"].sort(key=lambda x: x["below_pct"], reverse=True)
    res["arbitrage"].sort(key=lambda x: x["margin_pct"], reverse=True)
    return res


def _craft(rc: dict, by_key: dict, s: dict) -> dict:
    market = rc.get("market", "pixels")
    cost, missing, usd = 0.0, [], True
    for inp in rc.get("inputs", []):
        row = by_key.get((inp.get("market", market), inp["item"]))
        p = (row["buy_usd"] if row and row["buy_usd"] is not None else None)
        if p is None and row:
            usd, p = False, row["buy"] if row["buy"] is not None else row["price"]
        if p is None:
            missing.append(inp["item"])
            continue
        cost += p * inp.get("qty", 1)
    cost += rc.get("extra_cost", 0)
    out = rc["output"]
    orow = by_key.get((out.get("market", market), out["item"]))
    sell = None
    if orow:
        sell = orow["sell_usd"] if orow["sell_usd"] is not None else orow["price_usd"]
        if sell is None:
            usd = False
            sell = orow["sell"] if orow["sell"] is not None else orow["price"]
    else:
        missing.append(out["item"])
    fee = rc.get("fee_pct", s["default_fee_pct"]) / 100
    revenue = sell * out.get("qty", 1) * (1 - fee) if sell is not None else None
    ok = not missing and revenue is not None and cost > 0
    profit = revenue - cost if ok else None
    hours = rc.get("minutes", 0) / 60
    return {"name": rc["name"], "market": market, "cost": cost if not missing else None, "revenue": revenue,
            "profit": profit, "margin_pct": profit / cost * 100 if ok else None,
            "profit_per_hour": profit / hours if ok and hours else None, "unit": "USD" if usd else "native",
            "missing": missing}


def opportunity_alerts(db: DB, scan_res: dict, cfg: dict, ts: int) -> list[Alert]:
    s, cd = cfg["scanner"], cfg["alerts"]["cooldown_minutes"] * 4   # opportunities repeat less often
    out = []
    for x in scan_res["spreads"]:
        if x["margin_pct"] >= s["spread_min_pct"] and _cooldown_ok(db, "spread", x["market"], x["item_id"], ts, cd):
            out.append(Alert("spread", "warning", x["market"], x["item_id"], f"{x['name']}: {x['margin_pct']:.0f}% spread",
                             f"Buy: {_fmt(x['buy'])}\nSell: {_fmt(x['sell'])} {x['currency']}\nPotential margin: "
                             f"{x['margin_pct']:.0f}% (after configured fees)", x["margin_pct"], trigger_price=x["buy"]))
    for x in scan_res["crafts"]:
        if x["margin_pct"] is not None and x["margin_pct"] >= s["craft_min_pct"] \
                and _cooldown_ok(db, "craft", x["market"], x["name"], ts, cd):
            out.append(Alert("craft", "info", x["market"], x["name"], f"Craft {x['name']}: {x['margin_pct']:.0f}% margin",
                             f"Crafting cost: {_fmt(x['cost'])} {x['unit']}\nMarket value: {_fmt(x['revenue'])} {x['unit']} "
                             f"(after fees)\nProfit: {_fmt(x['profit'])} {x['unit']}", x["margin_pct"], trigger_price=x["cost"]))
    for x in scan_res["dips"]:
        if x["below_pct"] >= s["dip_pct"] and _cooldown_ok(db, "dip", x["market"], x["item_id"], ts, cd):
            out.append(Alert("dip", "info", x["market"], x["item_id"], f"{x['name']} {x['below_pct']:.0f}% below 7-day median",
                             f"Now {_fmt(x['price_usd'] or x['price'])}, median {_fmt(x['median_7d'])}", x["below_pct"],
                             trigger_price=x["price_usd"] or x["price"]))
    for x in scan_res["arbitrage"]:
        if x["margin_pct"] >= s["arbitrage_min_pct"] and _cooldown_ok(db, "arbitrage", x["buy_market"], x["name"], ts, cd):
            out.append(Alert("arbitrage", "warning", x["buy_market"], x["name"], f"Arbitrage {x['name']}: {x['margin_pct']:.0f}%",
                             f"Buy on {x['buy_market']} ${_fmt(x['buy_usd'])}, sell on {x['sell_market']} "
                             f"${_fmt(x['sell_usd'])}", x["margin_pct"], trigger_price=x["buy_usd"]))
    return out


def scorecards(db: DB, cfg: dict, scan_res: dict, ts: int) -> list[dict]:
    """A plain "is this market worth my time?" read per game, from the last 7 days.

    Signals: how many opportunities cleared your thresholds, best margins seen now,
    market activity (listings/volume), price swings, and whether data is flowing.
    It is a heuristic to decide where to look harder, not financial advice.
    """
    s = cfg["scanner"]
    week = ts - 7 * DAY
    markets = sorted({r["market"] for r in db.latest()} - {"chain_fees"})
    out = []
    for m in markets:
        n_items = db.q("SELECT COUNT(*) n FROM assets WHERE game=:m AND category!='token'", m=m)[0]["n"]
        opp_n = {r["k"]: r["c"] for r in db.q(
            """SELECT alert_type k, COUNT(*) c FROM alerts WHERE game=:m AND created_at>=:w
               AND alert_type IN ('spread','craft','dip','arbitrage') GROUP BY alert_type""", m=m, w=week)}
        moves = db.q("""SELECT COUNT(*) n FROM alerts WHERE game=:m AND created_at>=:w
                        AND alert_type IN ('up_pct','down_pct','jump')""", m=m, w=week)[0]["n"]
        vol = db.q("""SELECT AVG(h.volume) v FROM price_history h JOIN assets a ON a.id=h.asset_id
                      WHERE a.game=:m AND h.timestamp>=:w AND h.volume IS NOT NULL AND a.category!='token'""",
                   m=m, w=week)[0]["v"]
        r = db.q("SELECT SUM(ok) ok, COUNT(*) n FROM runs WHERE plugin=:m AND timestamp>=:w", m=m, w=week)[0]
        runs = (r["ok"], r["n"])
        best_spread = max((x["margin_pct"] for x in scan_res["spreads"] if x["market"] == m), default=None)
        best_craft = max((x["margin_pct"] for x in scan_res["crafts"] if x["market"] == m and x["margin_pct"] is not None),
                         default=None)
        best_dip = max((x["below_pct"] for x in scan_res["dips"] if x["market"] == m), default=None)
        token = next((x for x in scan_res["movers"] if x["market"] == m and x["item_id"].startswith("token:")), None)
        n_opp = sum(opp_n.values())
        reasons, score = [], 0
        if n_items == 0:
            reasons.append("No item prices yet, only tokens. Connect an item source first.")
        if n_opp >= 7:
            score += 2; reasons.append(f"{n_opp} opportunities over your thresholds this week.")
        elif n_opp >= 1:
            score += 1; reasons.append(f"{n_opp} opportunities over your thresholds this week.")
        else:
            reasons.append("No opportunities over your thresholds this week.")
        for label, v, th in (("spread", best_spread, s["spread_min_pct"]), ("craft margin", best_craft, s["craft_min_pct"])):
            if v is not None and v >= th:
                score += 1; reasons.append(f"Best {label} right now {v:.0f}%.")
        crafts = [x for x in scan_res["crafts"] if x["market"] == m and x["profit_per_hour"] is not None and x["unit"] == "USD"]
        best_hourly = max((x["profit_per_hour"] for x in crafts), default=None)
        min_hourly = s.get("min_usd_per_hour", 1.0)
        if best_hourly is not None and best_hourly < min_hourly:
            score -= 2
            reasons.append(f"Margins look big but pay about ${best_hourly:,.4f}/hour in real money, under your "
                           f"${min_hourly:g}/hour bar.")
        if vol is not None and vol < 5:
            score -= 1; reasons.append("Thin market: few listings or trades, so margins may not fill.")
        if token and token.get("chg_7d") is not None and token["chg_7d"] <= -25:
            score -= 1; reasons.append(f"Game token down {abs(token['chg_7d']):.0f}% in 7 days, rewards are losing value.")
        verdict = "Promising" if score >= 3 else "Watch" if score >= 1 else "Not yet"
        out.append({"market": m, "verdict": verdict, "score": score, "items": n_items, "opportunities_7d": n_opp,
                    "by_kind": opp_n, "price_moves_7d": moves, "avg_volume": vol, "best_spread": best_spread,
                    "best_craft": best_craft, "best_dip": best_dip, "best_usd_per_hour": best_hourly,
                    "token_chg_7d": token.get("chg_7d") if token else None,
                    "uptime": (runs[0] or 0) / runs[1] if runs and runs[1] else None, "reasons": reasons})
    return out
