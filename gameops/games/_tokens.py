"""Helper: turn CoinGecko ids into token Quotes for any plugin."""
from __future__ import annotations

from ..core.http import HttpError
from ..core.models import Quote


def token_quotes(plugin, tokens: dict[str, str]) -> list[Quote]:
    """tokens = {coingecko_id: SYMBOL}."""
    if not tokens:
        return []
    try:
        data = plugin.ctx.token_prices(list(tokens))
    except HttpError as e:
        plugin.log.warning("token prices failed: %s", e)
        return []
    out = []
    for cg_id, sym in tokens.items():
        d = data.get(cg_id) or {}
        if d.get("usd") is None:
            plugin.log.warning("no CoinGecko price for id %r", cg_id)
            continue
        out.append(plugin.q(item_id=f"token:{sym}", name=f"{sym} token", currency="USD",
                            buy=d["usd"], volume=d.get("usd_24h_vol"), usd_rate=1.0,
                            category="token", source="coingecko",
                            extra={"change_24h": d.get("usd_24h_change")}))
    return out
