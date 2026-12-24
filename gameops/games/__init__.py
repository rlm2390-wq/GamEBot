"""Plugin registry. To add a game: write games/<game>.py and add it here."""
from .axie import Axie
from .base import Plugin, PluginError
from .chain_fees import ChainFees
from .gods_unchained import GodsUnchained
from .pixels import Pixels
from .wow import WoW

PLUGINS: dict[str, type[Plugin]] = {p.name: p for p in (GodsUnchained, Axie, Pixels, WoW, ChainFees)}

__all__ = ["PLUGINS", "Plugin", "PluginError"]
