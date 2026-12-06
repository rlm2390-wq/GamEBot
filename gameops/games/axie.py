"""Axie Infinity.

Data sources (checked 2026-12-06):
- Axie marketplace GraphQL via the Sky Mavis API gateway:
  POST https://api-gateway.skymavis.com/graphql/axie-marketplace
  header  x-api-key: <your Sky Mavis Developer Console key>  (free; REQUIRED)
  Query shapes copied from the open-source axie-tools package (v1.8.0):
    axies(from,size,sort:PriceAsc,auctionType:Sale){ results{ id order{ currentPrice expiredAt } } }
    erc1155Token(tokenType, tokenId){ orders(from,size,sort:PriceAsc){ total data{ currentPrice expiredAt } } }
  Prices are in WETH wei (1e18).
- `criteria` on axies() (e.g. classes) is from older public queries: unverified,
  inspect the schema in the Sky Mavis GraphQL playground if it errors.
- Tokens AXS / SLP / RON via CoinGecko.
"""
from __future__ import annotations

import time

from ..core import http
from ..core.models import Quote
from ._tokens import token_quotes
from .base import Plugin, PluginError

GRAPHQL = "https://api-gateway.skymavis.com/graphql/axie-marketplace"

AXIES_Q = """query Floor($from:Int!,$size:Int!,$sort:SortBy,$auctionType:AuctionType,$criteria:AxieSearchCriteria){
  axies(from:$from,size:$size,sort:$sort,auctionType:$auctionType,criteria:$criteria){
    total results{ id order{ currentPrice expiredAt } } } }"""
AXIES_Q_NOCRIT = """query Floor($from:Int!,$size:Int!,$sort:SortBy,$auctionType:AuctionType){
  axies(from:$from,size:$size,sort:$sort,auctionType:$auctionType){
    total results{ id order{ currentPrice expiredAt } } } }"""
ERC1155_Q = """query E($tokenType:Erc1155Type!,$tokenId:String,$from:Int!,$size:Int!,$sort:SortBy=PriceAsc){
  erc1155Token(tokenType:$tokenType,tokenId:$tokenId){
    orders(from:$from,size:$size,sort:$sort){ total data{ currentPrice expiredAt } } } }"""


class Axie(Plugin):
    name = "axie"
    label = "Axie Infinity"

    def collect(self) -> list[Quote]:
        out = token_quotes(self, self.cfg.get("tokens", {"axie-infinity": "AXS", "smooth-love-potion": "SLP", "ronin": "RON"}))
        key = self.ctx.key("skymavis")
        if not key:
            self.log.warning("axie: no Sky Mavis API key (keys.skymavis / SKYMAVIS_API_KEY); tracking tokens only")
            return out
        weth_usd = self.ctx.usd("weth") or self.ctx.usd("ethereum")
        now = time.time()

        for seg in self.cfg.get("floors", [{"id": "all", "name": "Axie floor (any)"}]):
            variables = {"from": 0, "size": 20, "sort": "PriceAsc", "auctionType": "Sale"}
            query = AXIES_Q_NOCRIT
            if seg.get("criteria"):
                variables["criteria"] = seg["criteria"]
                query = AXIES_Q
            try:
                data = self._gql(key, query, variables)
            except (http.HttpError, PluginError) as e:
                self.log.warning("axie floor %s failed: %s", seg.get("id"), e)
                continue
            axies = (data.get("axies") or {})
            prices = sorted(int(a["order"]["currentPrice"]) / 1e18 for a in axies.get("results") or []
                            if a.get("order") and a["order"].get("currentPrice")
                            and (a["order"].get("expiredAt") or now + 1) > now)
            if prices:
                out.append(self.q(item_id=f"floor:{seg['id']}", name=seg.get("name", seg["id"]), currency="WETH",
                                  buy=prices[0], volume=axies.get("total"), usd_rate=weth_usd, category="nft",
                                  source="skymavis-axie-marketplace",
                                  extra={"second_cheapest": prices[1] if len(prices) > 1 else None}))

        for item in self.cfg.get("items", []):   # materials, consumables, runes, charms...
            try:
                data = self._gql(key, ERC1155_Q, {"tokenType": item["type"], "tokenId": str(item["id"]),
                                                  "from": 0, "size": 20, "sort": "PriceAsc"})
            except (http.HttpError, PluginError) as e:
                self.log.warning("axie item %s failed: %s", item, e)
                continue
            orders = ((data.get("erc1155Token") or {}).get("orders") or {})
            prices = sorted(int(o["currentPrice"]) / 1e18 for o in orders.get("data") or []
                            if o.get("currentPrice") and (o.get("expiredAt") or now + 1) > now)
            if prices:
                out.append(self.q(item_id=f"{item['type']}:{item['id']}", name=item.get("name", str(item["id"])),
                                  currency="WETH", buy=prices[0], volume=orders.get("total"), usd_rate=weth_usd,
                                  category="item", source="skymavis-axie-marketplace"))
        return out

    def _gql(self, key: str, query: str, variables: dict) -> dict:
        res = http.request_json(GRAPHQL, method="POST", payload={"query": query, "variables": variables},
                                headers={"x-api-key": key})
        if not isinstance(res, dict) or res.get("errors"):
            raise PluginError(f"GraphQL error: {(res or {}).get('errors')}")
        return res.get("data") or {}
