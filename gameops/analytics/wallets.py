"""Wallet tracker: READ-ONLY balances for public addresses you list in config.

GameOps never asks for, stores or uses private keys or seed phrases. It calls
eth_getBalance / ERC-20 balanceOf on public RPC endpoints, like a block explorer.
"""
from __future__ import annotations

import logging

from ..core import http
from ..core.context import Context
from ..core.models import Balance

log = logging.getLogger("gameops.wallets")

CHAINS = {
    "ronin": {"rpc": "https://api.roninchain.com/rpc", "native": "RON", "coingecko": "ronin"},
    "immutable_zkevm": {"rpc": "https://rpc.immutable.com", "native": "IMX", "coingecko": "immutable-x"},
    "ethereum": {"rpc": "https://ethereum-rpc.publicnode.com", "native": "ETH", "coingecko": "ethereum"},
}


def _addr(a: str) -> str:
    a = a.strip()
    if a.lower().startswith("ronin:"):
        a = "0x" + a[6:]
    if not (a.startswith("0x") and len(a) == 42):
        raise ValueError(f"not an EVM address: {a!r}")
    return a.lower()


def _erc20_call(rpc: str, contract: str, data: str) -> int:
    res = http.rpc(rpc, "eth_call", [{"to": contract, "data": data}, "latest"])
    return int(res, 16) if res and res != "0x" else 0


def collect(config: dict, ctx: Context) -> list[Balance]:
    out: list[Balance] = []
    for w in config.get("wallets", []):
        chain = w.get("chain", "ronin")
        c = {**CHAINS.get(chain, {}), **(w.get("chain_config") or {})}
        if not c.get("rpc"):
            log.warning("wallet %s: unknown chain %s", w.get("label"), chain)
            continue
        try:
            addr = _addr(w["address"])
            wei = int(http.rpc(c["rpc"], "eth_getBalance", [addr, "latest"]), 16)
            amt = wei / 1e18
            px = ctx.usd(c["coingecko"])
            out.append(Balance(w.get("label", addr[:8]), addr, chain, c["native"], amt, amt * px if px else None))
            for t in w.get("tokens", []):   # {symbol, contract, decimals?, coingecko?}
                data = "0x70a08231" + addr[2:].rjust(64, "0")
                raw = _erc20_call(c["rpc"], t["contract"], data)
                dec = t.get("decimals")
                if dec is None:
                    dec = _erc20_call(c["rpc"], t["contract"], "0x313ce567") or 18
                amt = raw / 10 ** int(dec)
                px = ctx.usd(t["coingecko"]) if t.get("coingecko") else None
                out.append(Balance(w.get("label", addr[:8]), addr, chain, t["symbol"], amt, amt * px if px else None))
        except (http.HttpError, ValueError, KeyError) as e:
            log.warning("wallet %s failed: %s", w.get("label"), e)
    return out
