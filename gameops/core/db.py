"""Database layer: SQLAlchemy Core on SQLite (swap the URL for Postgres later).

Tables follow the MVP spec:
  assets         one row per tracked asset, holding its latest price
  price_history  every pull, forever (asset_id -> assets.id)
  alerts         every alert fired (asset_id, alert_type, trigger_price, created_at)
plus metrics (profit calculator output), balances (wallet tracker) and runs (data health).
Timestamps are Unix seconds (UTC).
"""
from __future__ import annotations

import statistics
import time
from typing import Iterable, Optional

from sqlalchemy import (Column, Float, ForeignKey, Index, Integer, MetaData, String, Table, Text,
                        UniqueConstraint, create_engine, event, func, select, text)

from .models import Alert, Balance, Quote

md = MetaData()

assets = Table(
    "assets", md,
    Column("id", Integer, primary_key=True),
    Column("game", String(64), nullable=False),          # plugin name: gods_unchained, axie, pixels...
    Column("asset_name", String(256), nullable=False),
    Column("asset_id", String(256), nullable=False),     # id inside that game/market
    Column("current_price", Float),                      # reference price, native currency
    Column("timestamp", Integer),                        # time of current_price
    Column("category", String(32)), Column("currency", String(16)),
    Column("buy", Float), Column("sell", Float), Column("volume", Float),
    Column("price_usd", Float), Column("buy_usd", Float), Column("sell_usd", Float),
    Column("source", String(128)), Column("first_seen", Integer),
    UniqueConstraint("game", "asset_id", name="uq_asset"),
)

price_history = Table(
    "price_history", md,
    Column("id", Integer, primary_key=True),
    Column("asset_id", Integer, ForeignKey("assets.id"), nullable=False),
    Column("price", Float),
    Column("timestamp", Integer, nullable=False),
    Column("buy", Float), Column("sell", Float), Column("volume", Float),
    Column("currency", String(16)), Column("usd_rate", Float),
    Column("price_usd", Float), Column("buy_usd", Float), Column("sell_usd", Float),
    Column("source", String(128)),
    Index("ix_history_asset_ts", "asset_id", "timestamp"),
)

alerts = Table(
    "alerts", md,
    Column("id", Integer, primary_key=True),
    Column("asset_id", Integer, ForeignKey("assets.id")),   # null for recipe/arbitrage alerts
    Column("alert_type", String(32), nullable=False),        # up_pct, down_pct, weekly_high, spread, craft...
    Column("trigger_price", Float),
    Column("created_at", Integer, nullable=False),
    Column("game", String(64)), Column("subject", String(256)),   # subject = asset_id or recipe name
    Column("severity", String(16)), Column("title", Text), Column("message", Text),
    Column("value", Float), Column("notified", Integer, default=0),
    Index("ix_alerts_created", "created_at"),
)

metrics = Table(
    "metrics", md,
    Column("id", Integer, primary_key=True),
    Column("asset_id", Integer, ForeignKey("assets.id"), nullable=False),
    Column("timestamp", Integer, nullable=False),
    Column("gain_24h", Float), Column("gain_7d", Float), Column("gain_30d", Float),
    Column("ma_24h", Float), Column("ma_7d", Float), Column("volatility_7d", Float),
    Column("high_7d", Float), Column("low_7d", Float),
    Index("ix_metrics_asset_ts", "asset_id", "timestamp"),
)

balances = Table(
    "balances", md,
    Column("id", Integer, primary_key=True), Column("timestamp", Integer, nullable=False),
    Column("wallet", String(64)), Column("address", String(64)), Column("chain", String(32)),
    Column("asset", String(32)), Column("amount", Float), Column("usd_value", Float),
)

runs = Table(
    "runs", md,
    Column("id", Integer, primary_key=True), Column("timestamp", Integer, nullable=False),
    Column("plugin", String(64)), Column("ok", Integer), Column("n", Integer), Column("error", Text),
)

# Joined "latest" view used by the scanner and dashboard. Columns are aliased to short names.
LATEST_SQL = """SELECT a.id, a.game AS market, a.asset_id AS item_id, a.asset_name AS name, a.category, a.currency,
  a.buy, a.sell, a.volume, a.current_price AS price, a.price_usd, a.buy_usd, a.sell_usd, a.source,
  a.timestamp AS ts FROM assets a"""


class DB:
    def __init__(self, path_or_url: str):
        url = path_or_url if "://" in path_or_url else f"sqlite:///{path_or_url}"
        self.engine = create_engine(url, future=True)
        if url.startswith("sqlite"):
            @event.listens_for(self.engine, "connect")
            def _pragmas(conn, _):   # WAL lets the dashboard read while the collector writes
                cur = conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL")
                cur.execute("PRAGMA busy_timeout=30000")
                cur.close()
        md.create_all(self.engine)
        self._ids: dict[tuple[str, str], int] = {}

    def close(self):
        self.engine.dispose()

    def q(self, sql: str, **params) -> list:
        """Raw read query; rows behave like dicts (row['col'])."""
        with self.engine.connect() as c:
            return [r._mapping for r in c.execute(text(sql), params)]

    def asset_pk(self, market: str, item_id: str) -> Optional[int]:
        key = (market, item_id)
        if key not in self._ids:
            with self.engine.connect() as c:
                pk = c.execute(select(assets.c.id).where(assets.c.game == market, assets.c.asset_id == item_id)).scalar()
            if pk is None:
                return None
            self._ids[key] = pk
        return self._ids[key]

    # ---------- writes ----------
    def add_quotes(self, quotes: Iterable[Quote], ts: Optional[int] = None) -> int:
        ts = ts or int(time.time())
        n = 0
        with self.engine.begin() as c:
            for q in quotes:
                vals = dict(asset_name=q.name, category=q.category, currency=q.currency, current_price=q.price,
                            timestamp=ts, buy=q.buy, sell=q.sell, volume=q.volume, price_usd=q.usd(q.price),
                            buy_usd=q.usd(q.buy), sell_usd=q.usd(q.sell), source=q.source)
                pk = self._ids.get((q.market, q.item_id)) or c.execute(
                    select(assets.c.id).where(assets.c.game == q.market, assets.c.asset_id == q.item_id)).scalar()
                if pk is None:
                    pk = c.execute(assets.insert().values(game=q.market, asset_id=q.item_id, first_seen=ts, **vals)
                                   ).inserted_primary_key[0]
                else:
                    c.execute(assets.update().where(assets.c.id == pk).values(**vals))
                self._ids[(q.market, q.item_id)] = pk
                c.execute(price_history.insert().values(
                    asset_id=pk, price=q.price, timestamp=ts, buy=q.buy, sell=q.sell, volume=q.volume,
                    currency=q.currency, usd_rate=q.usd_rate, price_usd=q.usd(q.price), buy_usd=q.usd(q.buy),
                    sell_usd=q.usd(q.sell), source=q.source))
                n += 1
        return n

    def add_balances(self, bals: Iterable[Balance], ts: Optional[int] = None) -> int:
        ts = ts or int(time.time())
        rows = [dict(timestamp=ts, wallet=b.wallet, address=b.address, chain=b.chain, asset=b.asset,
                     amount=b.amount, usd_value=b.usd_value) for b in bals]
        if rows:
            with self.engine.begin() as c:
                c.execute(balances.insert(), rows)
        return len(rows)

    def add_alert(self, a: Alert, ts: Optional[int] = None) -> int:
        with self.engine.begin() as c:
            return c.execute(alerts.insert().values(
                asset_id=self.asset_pk(a.market, a.item_id), alert_type=a.kind, trigger_price=a.trigger_price,
                created_at=ts or int(time.time()), game=a.market, subject=a.item_id, severity=a.severity,
                title=a.title, message=a.message, value=a.value, notified=0)).inserted_primary_key[0]

    def mark_notified(self, alert_id: int):
        with self.engine.begin() as c:
            c.execute(alerts.update().where(alerts.c.id == alert_id).values(notified=1))

    def add_metrics(self, rows: list[dict]):
        if rows:
            with self.engine.begin() as c:
                c.execute(metrics.insert(), rows)

    def log_run(self, plugin: str, ok: bool, n: int, error: str = "", ts: Optional[int] = None):
        with self.engine.begin() as c:
            c.execute(runs.insert().values(timestamp=ts or int(time.time()), plugin=plugin, ok=int(ok), n=n,
                                           error=(error or "")[:500]))

    # ---------- reads ----------
    def history(self, market: str, item_id: str, since: int = 0, limit: int = 100000) -> list:
        pk = self.asset_pk(market, item_id)
        if pk is None:
            return []
        return self.q("""SELECT * FROM (SELECT id, timestamp AS ts, price, buy, sell, volume, currency, price_usd,
                         buy_usd, sell_usd, source FROM price_history WHERE asset_id=:pk AND timestamp>=:since
                         ORDER BY timestamp DESC LIMIT :lim) ORDER BY ts""", pk=pk, since=since, lim=limit)

    def latest(self, market: Optional[str] = None) -> list:
        if market:
            return self.q(LATEST_SQL + " WHERE a.game=:m ORDER BY a.game, a.asset_name", m=market)
        return self.q(LATEST_SQL + " ORDER BY a.game, a.asset_name")

    def price_at(self, market: str, item_id: str, ts: int) -> Optional[float]:
        pk = self.asset_pk(market, item_id)
        rows = self.q("""SELECT COALESCE(price_usd, price) p FROM price_history WHERE asset_id=:pk AND timestamp<=:ts
                         ORDER BY timestamp DESC LIMIT 1""", pk=pk, ts=ts) if pk else []
        return rows[0]["p"] if rows else None

    def prices_since(self, market: str, item_id: str, since: int) -> list[float]:
        pk = self.asset_pk(market, item_id)
        if pk is None:
            return []
        return [r["p"] for r in self.q("""SELECT COALESCE(price_usd, price) p FROM price_history WHERE asset_id=:pk
                AND timestamp>=:s AND price IS NOT NULL ORDER BY timestamp""", pk=pk, s=since)]

    def median_since(self, market: str, item_id: str, since: int) -> Optional[float]:
        vals = self.prices_since(market, item_id, since)
        return statistics.median(vals) if vals else None

    def last_alert_ts(self, kind: str, market: str, item_id: str) -> Optional[int]:
        with self.engine.connect() as c:
            return c.execute(select(func.max(alerts.c.created_at)).where(
                alerts.c.alert_type == kind, alerts.c.game == market, alerts.c.subject == item_id)).scalar()

    def recent_alerts(self, since: int = 0, limit: int = 200) -> list:
        return self.q("""SELECT id, created_at AS ts, alert_type AS kind, severity, game AS market, subject AS item_id,
                         title, message, value, trigger_price, notified FROM alerts WHERE created_at>=:s
                         ORDER BY created_at DESC LIMIT :l""", s=since, l=limit)

    def latest_balances(self) -> list:
        return self.q("""SELECT * FROM balances WHERE timestamp=(SELECT MAX(timestamp) FROM balances)
                         ORDER BY wallet, asset""")

    def balance_totals(self, since: int = 0) -> list:
        return self.q("""SELECT timestamp AS ts, SUM(COALESCE(usd_value,0)) usd FROM balances WHERE timestamp>=:s
                         GROUP BY timestamp ORDER BY timestamp""", s=since)

    def last_runs(self) -> list:
        return self.q("""SELECT r.timestamp AS ts, r.plugin, r.ok, r.n, r.error FROM runs r
                         JOIN (SELECT plugin, MAX(id) mid FROM runs GROUP BY plugin) m ON r.id=m.mid ORDER BY r.plugin""")

    def latest_metrics(self) -> dict:
        rows = self.q("""SELECT m.* FROM metrics m JOIN (SELECT asset_id, MAX(timestamp) t FROM metrics GROUP BY asset_id) x
                         ON m.asset_id=x.asset_id AND m.timestamp=x.t""")
        return {r["asset_id"]: r for r in rows}

    def max_ts(self) -> Optional[int]:
        with self.engine.connect() as c:
            return c.execute(select(func.max(price_history.c.timestamp))).scalar()
