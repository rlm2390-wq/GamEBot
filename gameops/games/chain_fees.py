"""Chain fees: gas price from public JSON-RPC, priced in USD.

Ronin RPC https://api.roninchain.com/rpc is the default used by the open-source
axie-tools package. Immutable zkEVM RPC https://rpc.immutable.com is from
Immutable's docs (verify). Gas units per action are rough estimates you can tune.
"""
from __future__ import annotations

from ..core import http
from ..core.models import Quote
from .base import Plugin

DEFAULT_CHAINS = {
    "ronin": {"rpc": "https://api.roninchain.com/rpc", "native": "RON", "coingecko": "ronin"},
    "immutable_zkevm": {"rpc": "https://rpc.immutable.com", "native": "IMX", "coingecko": "immutable-x"},
}
DEFAULT_ACTIONS = {"transfer": 21_000, "marketplace_trade": 250_000}   # gas units (estimates)


class ChainFees(Plugin):
    name = "chain_fees"
    label = "Chain fees"

    def collect(self) -> list[Quote]:
        out = []
        chains = self.cfg.get("chains", DEFAULT_CHAINS)
        actions = self.cfg.get("actions", DEFAULT_ACTIONS)
        for chain, c in chains.items():
            try:
                gwei = int(http.rpc(c["rpc"], "eth_gasPrice", []), 16) / 1e9
            except (http.HttpError, ValueError) as e:
                self.log.warning("%s gas price failed: %s", chain, e)
                continue
            native_usd = self.ctx.usd(c["coingecko"])
            for action, gas in actions.items():
                native_cost = gwei * 1e-9 * gas
                out.append(self.q(item_id=f"{chain}:{action}", name=f"{chain} {action.replace('_', ' ')} fee",
                                  currency=c["native"], buy=native_cost, usd_rate=native_usd, category="fee",
                                  source="json-rpc", extra={"gas_gwei": gwei, "gas_units": gas}))
        return out
