"""Plugin contract. A game/market module subclasses Plugin and implements collect().

Adding game #4 = drop a new file in gameops/games/, subclass Plugin, register
it in PLUGINS (games/__init__.py) and add a [plugins.<name>] block to config.
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ..core.models import Quote

if TYPE_CHECKING:
    from ..core.context import Context


class PluginError(RuntimeError):
    """Raised for a problem the user must fix (missing key, bad config)."""


class Plugin:
    name: str = "base"          # used as Quote.market
    label: str = "Base"         # human name in dashboard / Discord
    needs: tuple[str, ...] = ()  # config keys that must be set, e.g. ("keys.skymavis",)

    def __init__(self, cfg: dict, ctx: "Context"):
        self.cfg = cfg            # this plugin's [plugins.<name>] block
        self.ctx = ctx            # shared services (token prices, http, full config)
        self.log = logging.getLogger(f"gameops.{self.name}")

    def collect(self) -> list[Quote]:
        raise NotImplementedError

    def q(self, **kw) -> Quote:
        kw.setdefault("market", self.name)
        return Quote(**kw)
