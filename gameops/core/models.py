"""Plain data records shared by the core and every plugin."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class Quote:
    """One price observation for one item in one market.

    buy  = what you would PAY right now (lowest ask / floor listing).
    sell = what you would GET right now (highest bid). None when the market
           has no bids or the source does not expose them.
    price = the single "reference" price used for charts and change alerts
           (defaults to buy, else sell).
    All prices are stored in `currency` AND, when known, converted to USD.
    """
    market: str               # plugin name, e.g. "pixels", "axie", "gods_unchained"
    item_id: str              # stable id inside that market
    name: str
    currency: str             # "USD", "WETH", "PIXEL", "COINS", ...
    buy: Optional[float] = None
    sell: Optional[float] = None
    volume: Optional[float] = None    # 24h volume or listing count, if available
    usd_rate: Optional[float] = None  # 1 unit of `currency` in USD
    category: str = "item"            # "token", "item", "nft", "card", "fee", "resource"
    source: str = ""                  # where the number came from
    extra: dict = field(default_factory=dict)

    @property
    def price(self) -> Optional[float]:
        return self.buy if self.buy is not None else self.sell

    def usd(self, value: Optional[float]) -> Optional[float]:
        if value is None:
            return None
        if self.currency.upper() == "USD":
            return value
        return value * self.usd_rate if self.usd_rate is not None else None


@dataclass
class Balance:
    """A read-only wallet balance, taken from a public address."""
    wallet: str          # label from config
    address: str
    chain: str
    asset: str           # symbol
    amount: float
    usd_value: Optional[float] = None


@dataclass
class Alert:
    kind: str            # up_pct, down_pct, weekly_high, weekly_low, jump, spread, craft, dip, arbitrage, test
    severity: str        # "info", "warning", "critical"
    market: str
    item_id: str
    title: str
    message: str
    value: Optional[float] = None          # the % move or margin that triggered it
    trigger_price: Optional[float] = None  # the price at trigger time
