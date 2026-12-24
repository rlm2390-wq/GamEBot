"""Alert engine. Rules (thresholds in config [alerts]):

  up_pct / down_pct     price moved >= move_pct (default 20%) vs 24 hours ago
  weekly_high / low     price broke its 7-day high or low (needs min_days of history)
  jump                  sudden move since the previous poll (jump_pct, or a z-score outlier)

Each rule has a per-asset cooldown so Discord isn't spammed: jump uses cooldown_minutes,
the 24h and weekly rules use trend_cooldown_minutes (default once a day).
"""
from __future__ import annotations

import math
import statistics

from ..core.db import DB
from ..core.models import Alert, Quote

DAY = 86400


def _cooldown_ok(db: DB, kind: str, market: str, item_id: str, ts: int, minutes: float) -> bool:
    last = db.last_alert_ts(kind, market, item_id)
    return last is None or ts - last >= minutes * 60


def _fmt(v) -> str:
    """Readable number: 1,234 / 12.34 / 0.0001234 (never scientific notation)."""
    if v is None:
        return "—"
    a = abs(v)
    if a >= 100:
        return f"{v:,.0f}"
    if a >= 1:
        return f"{v:,.2f}"
    if a == 0:
        return "0"
    digits = max(2, -math.floor(math.log10(a)) + 2)   # 3 significant figures
    return f"{v:.{digits}f}".rstrip("0").rstrip(".")


def use_usd(usd_value, currency: str) -> bool:
    """Show USD unless it's sub-cent and the item has a native in-game unit (e.g. Pixels Coins)."""
    return usd_value is not None and (currency == "USD" or abs(usd_value) >= 0.01)


def _money(v, cur: str) -> str:
    return f"${_fmt(v)}" if cur == "USD" else f"{_fmt(v)} {cur}"


def detect_changes(db: DB, quotes: list[Quote], cfg: dict, ts: int) -> list[Alert]:
    """Call BEFORE the new quotes are stored, so history holds only earlier polls."""
    a = cfg["alerts"]
    out: list[Alert] = []
    for q in quotes:
        if q.price is None or q.price <= 0 or q.category == "fee":
            continue
        usd = q.usd(q.price)
        if not use_usd(usd, q.currency):
            usd = None
        cur, now_p = ("USD", usd) if usd is not None else (q.currency, q.price)
        week = db.history(q.market, q.item_id, since=ts - 7 * DAY)
        week = [r for r in week if r["ts"] < ts and r["price"]]
        if not week:
            continue
        val = (lambda r: r["price_usd"]) if usd is not None else (lambda r: r["price"])
        pts = [(r["ts"], val(r)) for r in week if val(r)]
        if not pts:
            continue

        def fire(kind, sev, title, msg, value):
            cd = a["cooldown_minutes"] if kind == "jump" else a["trend_cooldown_minutes"]
            if _cooldown_ok(db, kind, q.market, q.item_id, ts, cd):
                out.append(Alert(kind, sev, q.market, q.item_id, title, msg, value, trigger_price=now_p))

        # 1) ±move_pct vs ~24h ago
        ref = [p for t, p in pts if t <= ts - DAY + 1800]
        if ref:
            p24 = ref[-1]
            chg = (now_p - p24) / p24 * 100
            if abs(chg) >= a["move_pct"]:
                fire("up_pct" if chg > 0 else "down_pct", "critical" if abs(chg) >= 2 * a["move_pct"] else "warning",
                     f"{q.name} {chg:+.0f}% in 24h",
                     f"Price change: {chg:+.1f}%\nCurrent price: {_money(now_p, cur)}\n24h ago: {_money(p24, cur)}", chg)

        # 2) new 7-day high / low
        span_days = (ts - pts[0][0]) / DAY
        if span_days >= a["min_days_for_weekly"]:
            hi, lo = max(p for _, p in pts), min(p for _, p in pts)
            if now_p > hi:
                fire("weekly_high", "info", f"{q.name}: new 7-day high",
                     f"Current price: {_money(now_p, cur)} (previous high {_money(hi, cur)})", (now_p - hi) / hi * 100)
            elif now_p < lo:
                fire("weekly_low", "info", f"{q.name}: new 7-day low",
                     f"Current price: {_money(now_p, cur)} (previous low {_money(lo, cur)})", (now_p - lo) / lo * 100)

        # 3) sudden jump since the previous poll
        prev = pts[-1][1]
        jump = (now_p - prev) / prev * 100
        recent = [p for _, p in pts][-int(a["lookback_points"]):]
        z = None
        if len(recent) >= int(a["min_history"]):
            rets = [math.log(recent[i] / recent[i - 1]) for i in range(1, len(recent)) if recent[i - 1] > 0 and recent[i] > 0]
            sd = statistics.pstdev(rets) if len(rets) > 1 else 0
            if sd > 0:
                z = (math.log(now_p / prev) - statistics.fmean(rets)) / sd
        if abs(jump) >= a["jump_pct"] or (z is not None and abs(z) >= a["zscore"] and abs(jump) >= a["jump_pct"] / 4):
            zt = f" ({z:+.1f}σ vs normal)" if z is not None else ""
            fire("jump", "warning", f"{q.name} {'▲' if jump > 0 else '▼'} {jump:+.1f}% since last check",
                 f"{_money(prev, cur)} → {_money(now_p, cur)}{zt}", jump)
    return _merge_lockstep(out)


def _merge_lockstep(alerts: list[Alert]) -> list[Alert]:
    """Different items in one game moving by the SAME % in the same poll is almost always a
    currency/feed glitch, not trading. Collapse those into one low-severity data-check alert."""
    groups: dict[tuple, list[Alert]] = {}
    for x in alerts:
        if x.kind in ("jump", "up_pct", "down_pct") and x.value is not None:
            groups.setdefault((x.market, x.kind, round(x.value)), []).append(x)
    drop = set()
    merged = []
    for (market, kind, pct), xs in groups.items():
        if len(xs) < 2:
            continue
        drop.update(id(x) for x in xs)
        names = ", ".join(x.title.split(" ▲")[0].split(" ▼")[0].split(" +")[0].split(" -")[0] for x in xs[:4])
        merged.append(Alert("lockstep", "info", market, f"lockstep:{kind}",
                            f"{len(xs)} items moved {pct:+d}% together: likely a price-feed glitch",
                            f"{names}{'…' if len(xs) > 4 else ''}. Identical moves at the same moment usually mean "
                            f"a currency conversion changed, not real trades. Check before acting.", float(pct)))
    return [x for x in alerts if id(x) not in drop] + merged
