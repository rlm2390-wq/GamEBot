"""World of Warcraft (retail) auction house, via Blizzard's official Battle.net API.

Needs a free client ID + secret from https://develop.battle.net/access/clients
(keys.blizzard_client_id / keys.blizzard_client_secret, or BLIZZARD_CLIENT_ID /
BLIZZARD_CLIENT_SECRET). Read-only: GameOps never logs in to a WoW account,
never posts auctions and never plays. Selling gold for real money breaks
Blizzard's rules; "profit" here means gold, whose value we show via the WoW Token.

Endpoints (Game Data API, region us):
  POST https://oauth.battle.net/token                 client_credentials -> bearer token
  GET  /data/wow/auctions/commodities?namespace=dynamic-us
       region-wide commodities (ore, herbs, cloth...): auctions[{item{id}, quantity, unit_price}]
  GET  /data/wow/connected-realm/{id}/auctions?namespace=dynamic-us   per-realm gear (optional)
  GET  /data/wow/token/index?namespace=dynamic-us     WoW Token price, in copper
  GET  /data/wow/item/{id}?namespace=static-us&locale=en_US           item name
Prices are copper: 10,000 copper = 1 gold. Blizzard refreshes auction data about
hourly, so the plugin skips re-downloading commodities more often than
`refresh_minutes` (default 55) and the 15-minute schedule stays cheap.

Gold -> USD: one WoW Token costs $20 in the shop (US) and sells for `token gold`
on the AH, so 1 gold ~ $20 / token_gold. That's game-time value, not cash.
"""
from __future__ import annotations

import time
from collections import defaultdict

from ..core import http
from ..core.models import Quote
from .base import Plugin, PluginError

COPPER_PER_GOLD = 10_000


class WoW(Plugin):
    name = "wow"
    label = "World of Warcraft"

    def __init__(self, cfg, ctx):
        super().__init__(cfg, ctx)
        self.region = cfg.get("region", "us").lower()
        self.api = f"https://{self.region}.api.blizzard.com"
        self._token: str | None = None

    # ---------- API plumbing ----------
    def _auth(self) -> str:
        if self._token:
            return self._token
        cid, sec = self.ctx.key("blizzard_client_id"), self.ctx.key("blizzard_client_secret")
        if not cid or not sec:
            raise PluginError("wow: set keys.blizzard_client_id and keys.blizzard_client_secret "
                              "(free at develop.battle.net)")
        res = http.post_form("https://oauth.battle.net/token", {"grant_type": "client_credentials"}, auth=(cid, sec))
        self._token = (res or {}).get("access_token")
        if not self._token:
            raise PluginError(f"wow: no access_token from Battle.net OAuth: {res}")
        return self._token

    def _get(self, path: str, namespace: str, **params) -> dict:
        q = "&".join([f"namespace={namespace}-{self.region}"] + [f"{k}={v}" for k, v in params.items()])
        return http.request_json(f"{self.api}{path}?{q}", headers={"Authorization": f"Bearer {self._auth()}"},
                                 timeout=120) or {}

    # ---------- collection ----------
    def collect(self) -> list[Quote]:
        out: list[Quote] = []
        if not (self.ctx.key("blizzard_client_id") and self.ctx.key("blizzard_client_secret")):
            self.log.warning("wow: no Blizzard API keys yet (keys.blizzard_client_id / _secret); skipping")
            return out
        token_gold = None
        try:
            tok = self._get("/data/wow/token/index", "dynamic")
            token_gold = tok["price"] / COPPER_PER_GOLD
        except (http.HttpError, KeyError, TypeError) as e:
            self.log.warning("wow token price failed: %s", e)
        token_usd = float(self.cfg.get("token_usd", 20.0))
        gold_usd = token_usd / token_gold if token_gold else None
        if token_gold:
            out.append(self.q(item_id="token:WOW", name="WoW Token", currency="GOLD", buy=token_gold,
                              usd_rate=gold_usd, category="token", source="battle.net",
                              extra={"usd_per_gold": gold_usd}))

        if not self._commodities_due():
            self.log.info("wow: commodities refreshed < %s min ago, skipping (Blizzard updates hourly)",
                          self.cfg.get("refresh_minutes", 55))
            return out
        try:
            data = self._get("/data/wow/auctions/commodities", "dynamic")
        except http.HttpError as e:
            self.log.warning("wow commodities failed: %s", e)
            return out
        out += self.commodity_quotes(data.get("auctions") or [], gold_usd)
        return out

    def _commodities_due(self) -> bool:
        db = getattr(self.ctx, "db", None)
        if db is None:
            return True
        rows = db.q("""SELECT MAX(h.timestamp) t FROM price_history h JOIN assets a ON a.id=h.asset_id
                       WHERE a.game='wow' AND a.category='commodity'""")
        last = rows[0]["t"] if rows else None
        return not last or time.time() - last >= float(self.cfg.get("refresh_minutes", 55)) * 60

    def commodity_quotes(self, auctions: list[dict], gold_usd: float | None) -> list[Quote]:
        """Aggregate raw commodity auctions into one quote per item.
        buy   = cheapest unit price (gold)
        extra.buy_n = average price to buy `depth_units` units walking up the book (what you'd really pay)
        volume = total units listed (market depth)."""
        book: dict[int, list[tuple[float, int]]] = defaultdict(list)
        for a in auctions:
            try:
                book[int(a["item"]["id"])].append((a["unit_price"] / COPPER_PER_GOLD, int(a.get("quantity", 1))))
            except (KeyError, TypeError, ValueError):
                continue
        watch = {int(i["id"]): i.get("name") for i in self.cfg.get("items", [])}
        top_n = int(self.cfg.get("top_volume", 25 if not watch else 0))
        if top_n:
            busiest = sorted(book, key=lambda i: sum(q for _, q in book[i]), reverse=True)[:top_n]
            for i in busiest:
                watch.setdefault(i, None)
        depth = int(self.cfg.get("depth_units", 100))
        out = []
        for item_id, name in watch.items():
            orders = sorted(book.get(item_id, []))
            if not orders:
                continue
            units = sum(q for _, q in orders)
            need, cost = min(depth, units), 0.0
            left = need
            for price, qty in orders:
                take = min(left, qty)
                cost += take * price
                left -= take
                if not left:
                    break
            out.append(self.q(item_id=f"item:{item_id}", name=name or self._item_name(item_id), currency="GOLD",
                              buy=orders[0][0], volume=units, usd_rate=gold_usd, category="commodity",
                              source="battle.net-auctions",
                              extra={"buy_n": cost / need if need else None, "depth_units": need,
                                     "listings": len(orders)}))
        return out

    def _item_name(self, item_id: int) -> str:
        db = getattr(self.ctx, "db", None)
        if db is not None:   # reuse a name we stored before; saves an API call per item per run
            rows = db.q("SELECT asset_name FROM assets WHERE game='wow' AND asset_id=:a", a=f"item:{item_id}")
            if rows and not rows[0]["asset_name"].startswith("Item "):
                return rows[0]["asset_name"]
        try:
            return self._get(f"/data/wow/item/{item_id}", "static", locale=self.cfg.get("locale", "en_US"))["name"]
        except (http.HttpError, KeyError, TypeError):
            return f"Item {item_id}"
