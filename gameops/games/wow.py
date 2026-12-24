"""World of Warcraft (retail), via Blizzard's official Battle.net API.

Data sources (Blizzard Game Data API, docs: https://develop.battle.net/documentation):
- OAuth client-credentials token: POST https://oauth.battle.net/token
  (free client id + secret from https://develop.battle.net/access/clients).
- Commodities auction house (ore, herbs, cloth, reagents...), one market for the
  whole region: GET /data/wow/auctions/commodities?namespace=dynamic-<region>.
  Blizzard refreshes it about once an hour; prices are in copper (10,000 = 1 gold).
- WoW Token price in gold: GET /data/wow/token/index?namespace=dynamic-<region>.
- Item names: GET /data/wow/item/<id>?namespace=static-<region> (cached on disk).

Gold -> USD: the WoW Token costs $20 (US) and sells for `token_price` gold, so
1 gold = 20 / token_price USD. That is the only rate Blizzard allows; selling
gold for cash is against the WoW terms. This plugin only READS public market
data. It never logs in to a game account, posts auctions or plays.
"""
from __future__ import annotations

import base64
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from ..core import http
from ..core.models import Quote
from .base import Plugin

COPPER_PER_GOLD = 10_000
TOKEN_USD = 20.0     # US price of one WoW Token; set token_usd in config for other regions
CACHE_FILE = "wow_cache.json"


def summarize_commodities(auctions: list[dict], depth_pct: float = 5.0) -> dict[int, dict]:
    """Per item: floor, depth price (avg unit price of the cheapest depth_pct% of
    listed quantity, robust to a single cheap listing), listed quantity, listings.
    Prices in gold."""
    by_item: dict[int, list[tuple[int, int]]] = {}
    for a in auctions:
        try:
            iid, price, qty = int(a["item"]["id"]), int(a["unit_price"]), int(a.get("quantity", 1))
        except (KeyError, TypeError, ValueError):
            continue
        if price > 0 and qty > 0:
            by_item.setdefault(iid, []).append((price, qty))
    out = {}
    for iid, rows in by_item.items():
        rows.sort()
        total = sum(q for _, q in rows)
        want = max(1, int(total * depth_pct / 100))
        got = cost = 0
        for price, qty in rows:
            take = min(qty, want - got)
            got += take
            cost += take * price
            if got >= want:
                break
        out[iid] = {"floor": rows[0][0] / COPPER_PER_GOLD, "depth": cost / got / COPPER_PER_GOLD,
                    "quantity": total, "listings": len(rows),
                    "market_value": sum(p * q for p, q in rows) / COPPER_PER_GOLD}
    return out


class WoW(Plugin):
    name = "wow"
    label = "World of Warcraft"

    # ---------- plumbing ----------
    @property
    def region(self) -> str:
        return str(self.cfg.get("region", "us")).lower()

    @property
    def api(self) -> str:
        return f"https://{self.region}.api.blizzard.com"

    def _cache_path(self) -> Path:
        return Path(self.ctx.config.get("_config_dir", ".")) / CACHE_FILE

    def _load_cache(self) -> dict:
        try:
            return json.loads(self._cache_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def _save_cache(self, cache: dict) -> None:
        try:
            self._cache_path().write_text(json.dumps(cache), encoding="utf-8")
        except OSError as e:
            self.log.warning("could not write %s: %s", CACHE_FILE, e)

    def _token(self) -> str:
        cid, secret = self.ctx.key("blizzard_client_id"), self.ctx.key("blizzard_client_secret")
        if not cid or not secret:
            return ""
        auth = base64.b64encode(f"{cid}:{secret}".encode()).decode()
        req = urllib.request.Request("https://oauth.battle.net/token", method="POST",
                                     data=urllib.parse.urlencode({"grant_type": "client_credentials"}).encode(),
                                     headers={"Authorization": f"Basic {auth}", "User-Agent": http.USER_AGENT,
                                              "Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.loads(r.read())["access_token"]
        except urllib.error.HTTPError as e:
            raise http.HttpError(f"Battle.net login failed (HTTP {e.code}). Check the client id/secret.") from e

    def _get(self, path: str, namespace: str, bearer: str, timeout: float = 30) -> dict:
        sep = "&" if "?" in path else "?"
        url = f"{self.api}{path}{sep}namespace={namespace}-{self.region}&locale={self.cfg.get('locale', 'en_US')}"
        return http.request_json(url, headers={"Authorization": f"Bearer {bearer}"}, timeout=timeout) or {}

    # ---------- collect ----------
    def collect(self) -> list[Quote]:
        bearer = self._token()
        if not bearer:
            self.log.warning("wow: no Battle.net keys (keys.blizzard_client_id / blizzard_client_secret); skipping")
            return []
        cache = self._load_cache()
        out: list[Quote] = []

        token = self._get("/data/wow/token/index", "dynamic", bearer)
        token_gold = (token.get("price") or 0) / COPPER_PER_GOLD
        usd_per_gold = float(self.cfg.get("token_usd", TOKEN_USD)) / token_gold if token_gold else None
        if token_gold:
            out.append(self.q(item_id="wow_token", name="WoW Token", currency="GOLD", buy=token_gold,
                              usd_rate=usd_per_gold, category="token", source="battle.net token/index"))

        # The commodities feed is big and only changes hourly: skip re-downloading it more often.
        every = float(self.cfg.get("commodities_every_minutes", 55)) * 60
        if time.time() - cache.get("commodities_at", 0) < every:
            self.log.info("wow: commodities fetched %.0f min ago; next pull after %.0f min",
                          (time.time() - cache["commodities_at"]) / 60, every / 60)
            return out

        data = self._get("/data/wow/auctions/commodities", "dynamic", bearer, timeout=180)
        summary = summarize_commodities(data.get("auctions") or [], float(self.cfg.get("depth_pct", 5.0)))
        cache["commodities_at"] = time.time()

        watch = {int(i["id"] if isinstance(i, dict) else i): (i.get("name") if isinstance(i, dict) else None)
                 for i in self.cfg.get("items", [])}
        top_n = int(self.cfg.get("top_commodities", 25))
        if top_n:
            ranked = sorted(summary, key=lambda i: summary[i]["market_value"], reverse=True)
            for iid in ranked[:top_n]:
                watch.setdefault(iid, None)

        names = cache.setdefault("names", {})
        for iid, name in watch.items():
            s = summary.get(iid)
            if not s:
                continue
            if not name:
                name = names.get(str(iid))
                if not name:
                    try:
                        name = self._get(f"/data/wow/item/{iid}", "static", bearer).get("name") or f"Item {iid}"
                        names[str(iid)] = name
                    except http.HttpError as e:
                        self.log.warning("wow: item %s name lookup failed: %s", iid, e)
                        name = f"Item {iid}"
            out.append(self.q(item_id=f"item:{iid}", name=name, currency="GOLD", buy=s["depth"],
                              volume=s["quantity"], usd_rate=usd_per_gold, category="resource",
                              source="battle.net commodities",
                              extra={"floor": s["floor"], "listings": s["listings"]}))
        self._save_cache(cache)
        return out
