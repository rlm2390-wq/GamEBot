"""Shared services handed to every plugin during one collection run."""
from __future__ import annotations

import logging
from typing import Optional

from . import http

log = logging.getLogger("gameops.context")

COINGECKO = "https://api.coingecko.com/api/v3"
COINGECKO_PRO = "https://pro-api.coingecko.com/api/v3"


class Context:
    def __init__(self, config: dict):
        self.config = config
        self._usd: dict[str, dict] = {}

    def key(self, name: str) -> str:
        return (self.config.get("keys") or {}).get(name, "") or ""

    def token_prices(self, ids: list[str]) -> dict[str, dict]:
        """CoinGecko simple/price, cached for the run. Returns {id: {usd, usd_24h_change, usd_24h_vol}}."""
        missing = [i for i in ids if i not in self._usd]
        if missing:
            key = self.key("coingecko")
            # Free "demo" keys use the public host + x-cg-demo-api-key; no key works too, at a lower rate limit.
            base, headers = COINGECKO, ({"x-cg-demo-api-key": key} if key else {})
            if key.startswith("CG-pro-"):
                base, headers = COINGECKO_PRO, {"x-cg-pro-api-key": key}
            url = (f"{base}/simple/price?ids={','.join(missing)}&vs_currencies=usd"
                   "&include_24hr_change=true&include_24hr_vol=true")
            data = http.request_json(url, headers=headers) or {}
            for i in missing:
                self._usd[i] = data.get(i, {})
        return {i: self._usd.get(i, {}) for i in ids}

    def usd(self, coingecko_id: str) -> Optional[float]:
        try:
            return self.token_prices([coingecko_id]).get(coingecko_id, {}).get("usd")
        except http.HttpError as e:
            log.warning("price lookup for %s failed: %s", coingecko_id, e)
            return None
