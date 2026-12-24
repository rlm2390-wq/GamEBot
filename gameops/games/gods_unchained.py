"""Gods Unchained cards.

Data sources (checked 2026-12-06):
- PRICES: Immutable zkEVM Orderbook / Metadata Search API, endpoint
  GET https://api.immutable.com/v1/chains/imtbl-zkevm-mainnet/search/stacks
  Each "stack" groups identical cards and carries market.floor_listing (lowest
  ask = buy), market.top_bid (best bid = sell) and market.last_trade.
  Confirmed from Immutable's official generated client (@imtbl/generated-clients)
  and by a live call on 2026-12-06 (Demogorgon: floor in ETH/IMX, bids in GODS,
  each with converted_prices.USD). volume = stack_count (copies of that card).
  Public; an API key is optional (sent as x-immutable-api-key if you set one -
  header name is our best reading of Immutable's docs, unverified).
- The older GU API (https://api.godsunchained.com/v0/) documents card METADATA
  (protos, cards, users, decks) but NO prices, so it isn't used for prices here.
- Card contract on Immutable zkEVM: 0x06d92B637dFCdF95a2FaBa04EF22b2a096029b69
  ("Gods Unchained Cards" on sphere.market). Verify on explorer.immutable.com.
"""
from __future__ import annotations

from urllib.parse import urlencode

from ..core import http
from ..core.models import Quote
from ._tokens import token_quotes
from .base import Plugin, PluginError

API = "https://api.immutable.com/v1/chains/{chain}/search/stacks"
DEFAULT_CONTRACT = "0x06d92B637dFCdF95a2FaBa04EF22b2a096029b69"

# payment token symbol -> CoinGecko id for USD conversion
SYMBOL_TO_CG = {"IMX": "immutable-x", "WIMX": "immutable-x", "ETH": "ethereum", "WETH": "ethereum",
                "USDC": "usd-coin", "GODS": "gods-unchained"}


def _amount(price_details: dict | None) -> tuple[float | None, str, dict]:
    """Return (amount in whole tokens, symbol, converted_prices) from a MarketPriceDetails."""
    if not price_details:
        return None, "", {}
    tok = price_details.get("token") or {}
    sym = (tok.get("symbol") or ("IMX" if tok.get("type") == "NATIVE" else "?")).upper()
    dec = tok.get("decimals") or 18
    # fee_inclusive_amount is what a buyer actually pays; fall back to amount.
    raw = price_details.get("fee_inclusive_amount") or price_details.get("amount")
    try:
        val = int(raw) / 10 ** int(dec)
    except (TypeError, ValueError):
        val = None
    return val, sym, price_details.get("converted_prices") or {}


class GodsUnchained(Plugin):
    name = "gods_unchained"
    label = "Gods Unchained"

    def collect(self) -> list[Quote]:
        out = token_quotes(self, self.cfg.get("tokens", {"gods-unchained": "GODS", "immutable-x": "IMX"}))
        contract = self.cfg.get("contract_address", DEFAULT_CONTRACT)
        chain = self.cfg.get("chain", "imtbl-zkevm-mainnet")
        headers = {}
        if self.ctx.key("immutable"):
            headers["x-immutable-api-key"] = self.ctx.key("immutable")

        searches = list(self.cfg.get("cards", []))      # watchlist by card name
        if not searches and not self.cfg.get("scan_cheapest", 0):
            raise PluginError("gods_unchained: add card names to `cards` or set `scan_cheapest` in config")

        seen: set[str] = set()
        requests = [{"keyword": c} for c in searches]
        if self.cfg.get("scan_cheapest"):
            requests.append({"sort_by": "cheapest_first", "page_size": int(self.cfg["scan_cheapest"])})
        for extra in requests:
            params = {"contract_address": contract, "only_if_has_active_listings": "true",
                      "page_size": extra.pop("page_size", self.cfg.get("matches_per_card", 5)), **extra}
            url = API.format(chain=chain) + "?" + urlencode(params)
            try:
                data = http.request_json(url, headers=headers)
            except http.HttpError as e:
                self.log.warning("stack search %s failed: %s", extra, e)
                continue
            for bundle in (data or {}).get("result", []):
                q = self._quote(bundle)
                if q and q.item_id not in seen:
                    seen.add(q.item_id)
                    out.append(q)
        return out

    def _quote(self, bundle: dict) -> Quote | None:
        """Prices are stored in USD using the API's own converted_prices (floors and bids can be in
        different tokens: ETH, IMX, GODS...). Verified live 2026-12-06 against the Demogorgon stacks."""
        stack = bundle.get("stack") or {}
        market = bundle.get("market") or {}
        attrs = {a.get("trait_type"): a.get("value") for a in (stack.get("attributes") or []) if isinstance(a, dict)}
        quality = attrs.get("Quality")
        name = stack.get("name") or stack.get("stack_id")
        if quality:
            name = f"{name} ({quality})"
        buy = self._usd((market.get("floor_listing") or {}).get("price_details"), fee_inclusive=True)
        sell = self._usd((market.get("top_bid") or {}).get("price_details"), fee_inclusive=False)
        if buy is None and sell is None:
            return None
        lt = (market.get("last_trade") or {}).get("price_details") or []
        last = self._usd(lt[0] if isinstance(lt, list) and lt else None, fee_inclusive=True)
        fl = (market.get("floor_listing") or {}).get("price_details") or {}
        native, sym, _ = _amount(fl)
        return self.q(item_id=stack.get("stack_id") or name, name=name, currency="USD", buy=buy, sell=sell,
                      volume=bundle.get("stack_count"), usd_rate=1.0, category="card",
                      source="immutable-zkevm-orderbook",
                      extra={"last_trade_usd": last, "quality": quality, "proto": attrs.get("Proto"),
                             "rarity": attrs.get("Rarity"), "floor_native": native, "floor_token": sym})

    def _usd(self, pd: dict | None, fee_inclusive: bool) -> float | None:
        """USD value of a MarketPriceDetails. A buyer pays fee_inclusive_amount; a seller hitting a bid
        receives roughly `amount`. converted_prices.USD is quoted on the fee-inclusive amount."""
        if not pd:
            return None
        amt, sym, conv = _amount(pd)
        try:
            usd = float(conv["USD"]) if conv.get("USD") is not None else None
        except (TypeError, ValueError):
            usd = None
        # Cross-check the API's USD figure against CoinGecko. If they disagree by more than
        # max_conversion_gap_pct, trust CoinGecko: a bad exchange rate on one side once made
        # every ETH-priced card "drop 38%" and then "jump 57%" together (Dec 22-23, 2026).
        own = None
        if amt is not None and SYMBOL_TO_CG.get(sym):
            rate = self.ctx.usd(SYMBOL_TO_CG[sym])
            own = amt * rate if rate else None
        if usd is None:
            usd = own
        elif own:
            gap = abs(usd - own) / own * 100
            if gap > float(self.cfg.get("max_conversion_gap_pct", 15)):
                self.log.warning("USD conversion mismatch for %s %s: api $%.2f vs coingecko $%.2f; using coingecko",
                                 amt, sym, usd, own)
                usd = own
        if usd is not None and not fee_inclusive:
            try:
                usd *= int(pd["amount"]) / int(pd.get("fee_inclusive_amount") or pd["amount"])
            except (KeyError, TypeError, ValueError, ZeroDivisionError):
                pass
        return usd
