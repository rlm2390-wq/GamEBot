"""GameOps: one market monitor, many game plugins.

Core: database, Discord alerts, profit calculator, wallet tracker, dashboard.
Plugins: one module per game or market (Pixels, Axie, Gods Unchained, ...).

GameOps only READS public data. It never signs transactions, never holds
private keys and never automates in-game actions.
"""
__version__ = "0.1.0"
