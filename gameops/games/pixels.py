"""Pixels (pixels.xyz, Ronin).

Data sources (checked 2026-12-06):
- PIXEL token: CoinGecko id "pixels" (confirmed).
- In-game marketplace items (Popberry, Wood, ...): NO documented public API was
  found. Pixels' own docs describe no data export, and the community sites we
  checked expose none. So this plugin supports two inputs you control:
    1. `manual_csv`  - a CSV you (or a helper) fill from the in-game market.
       Columns: item_id,name,buy,sell,volume[,currency]
    2. `http_json`   - any JSON endpoint you find later (e.g. by inspecting the
       game's own network traffic in your browser). You map the fields in config.
       Use this only where the game's terms allow it.
- Coins -> USD: Pixels sells 5,000,000 Coins for $1.10 (eGamers, 2026-11-25),
  so the default rate is 1.10 / 5,000,000 USD per Coin. Override with coins_usd.
"""
from __future__ import annotations

import csv
import os
from pathlib import Path

from ..core import http
from ..core.models import Quote
from ._tokens import token_quotes
from .base import Plugin

DEFAULT_COINS_USD = 1.10 / 5_000_000


def _dig(obj, path: str):
    """Follow a dotted path like 'data.items' (list indexes allowed: 'a.0.b')."""
    for part in [p for p in path.split(".") if p]:
        if isinstance(obj, list):
            obj = obj[int(part)]
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return None
    return obj


def _num(v):
    try:
        return float(v) if v not in (None, "") else None
    except (TypeError, ValueError):
        return None


class Pixels(Plugin):
    name = "pixels"
    label = "Pixels"

    def collect(self) -> list[Quote]:
        out = token_quotes(self, self.cfg.get("tokens", {"pixels": "PIXEL", "ronin": "RON"}))
        coins_usd = float(self.cfg.get("coins_usd", DEFAULT_COINS_USD))
        pixel_usd = next((q.buy for q in out if q.item_id == "token:PIXEL"), None)
        rates = {"COINS": coins_usd, "PIXEL": pixel_usd, "USD": 1.0}

        if self.cfg.get("manual_csv"):
            out += self._from_csv(self.cfg["manual_csv"], rates)
        for src in self.cfg.get("http_json", []):
            out += self._from_http(src, rates)
        return out

    def _from_csv(self, path: str, rates: dict) -> list[Quote]:
        p = Path(path)
        if not p.is_absolute():
            p = Path(self.ctx.config.get("_config_dir", os.getcwd())) / p
        if not p.exists():
            self.log.warning("pixels manual_csv %s not found", p)
            return []
        out = []
        with open(p, newline="") as fh:
            for row in csv.DictReader(fh):
                if not row.get("item_id"):
                    continue
                cur = (row.get("currency") or "COINS").upper()
                out.append(self.q(item_id=row["item_id"], name=row.get("name") or row["item_id"], currency=cur,
                                  buy=_num(row.get("buy")), sell=_num(row.get("sell")), volume=_num(row.get("volume")),
                                  usd_rate=rates.get(cur), category=row.get("category") or "resource",
                                  source=f"manual:{p.name}"))
        return out

    def _from_http(self, src: dict, rates: dict) -> list[Quote]:
        """src keys: url, items_path, id, name, buy, sell, volume, currency, headers, divisor."""
        try:
            data = http.request_json(src["url"], headers=src.get("headers") or {})
        except http.HttpError as e:
            self.log.warning("pixels http_json %s failed: %s", src.get("url"), e)
            return []
        rows = _dig(data, src.get("items_path", "")) or []
        if isinstance(rows, dict):
            rows = [dict(v, _key=k) if isinstance(v, dict) else {"_key": k, "value": v} for k, v in rows.items()]
        div = float(src.get("divisor", 1))
        cur = src.get("currency", "COINS").upper()
        out = []
        for r in rows:
            iid = _dig(r, src.get("id", "id"))
            if iid is None:
                continue
            buy, sell = _num(_dig(r, src.get("buy", "buy"))), _num(_dig(r, src["sell"])) if src.get("sell") else None
            out.append(self.q(item_id=str(iid), name=str(_dig(r, src.get("name", "name")) or iid), currency=cur,
                              buy=buy / div if buy is not None else None, sell=sell / div if sell is not None else None,
                              volume=_num(_dig(r, src["volume"])) if src.get("volume") else None,
                              usd_rate=rates.get(cur), category="resource", source=f"http:{src['url'][:60]}"))
        return out
