"""Loads config.toml (stdlib tomllib, Python 3.11+).

Secrets (Discord webhook, API keys) may live in the file OR in environment
variables, which win. Env names: GAMEOPS_DISCORD_WEBHOOK, GAMEOPS_DISCORD_BOT_TOKEN,
GAMEOPS_SMTP_PASSWORD, SKYMAVIS_API_KEY,
COINGECKO_API_KEY, IMMUTABLE_API_KEY.
"""
from __future__ import annotations

import os
import tomllib
from pathlib import Path
from typing import Any

ENV_OVERRIDES = {
    ("discord", "webhook_url"): "GAMEOPS_DISCORD_WEBHOOK",
    ("discord", "bot_token"): "GAMEOPS_DISCORD_BOT_TOKEN",
    ("email", "password"): "GAMEOPS_SMTP_PASSWORD",
    ("keys", "skymavis"): "SKYMAVIS_API_KEY",
    ("keys", "coingecko"): "COINGECKO_API_KEY",
    ("keys", "immutable"): "IMMUTABLE_API_KEY",
    ("keys", "blizzard_client_id"): "BLIZZARD_CLIENT_ID",
    ("keys", "blizzard_client_secret"): "BLIZZARD_CLIENT_SECRET",
}

DEFAULTS: dict[str, Any] = {
    "core": {"database": "gameops.db", "interval_minutes": 15, "user_agent": "GameOps/0.1 (personal market monitor)"},
    "discord": {"webhook_url": "", "bot_token": "", "command_prefix": "!", "min_severity": "warning", "max_per_run": 10},
    "email": {"enabled": False, "smtp_host": "", "smtp_port": 587, "username": "", "password": "",
              "from_addr": "", "to_addrs": [], "min_severity": "critical", "starttls": True},
    "alerts": {
        "move_pct": 20.0,           # up/down this much vs 24h ago -> alert
        "min_days_for_weekly": 3,   # need this much history before "new 7-day high/low" fires
        "jump_pct": 10.0,           # sudden move since the previous poll
        "zscore": 3.0,              # ...or a move this many std-devs from normal
        "lookback_points": 96,      # 96 x 15 min = 24 h for the z-score
        "min_history": 8,
        "cooldown_minutes": 360,    # don't repeat a "jump" alert for an asset sooner
        "trend_cooldown_minutes": 1440,  # 24h-move and weekly high/low: at most once a day per asset
    },
    "scanner": {
        "spread_min_pct": 15.0,     # bid/ask margin after fees worth flagging
        "craft_min_pct": 10.0,
        "dip_pct": 15.0,            # price this far below its 7-day median
        "arbitrage_min_pct": 8.0,
        "default_fee_pct": 0.0,
        "min_usd_per_hour": 1.0,    # a craft loop paying less than this per hour isn't "worth it"
    },
    "keys": {"skymavis": "", "coingecko": "", "immutable": "", "blizzard_client_id": "", "blizzard_client_secret": ""},
    "plugins": {},
    "wallets": [],
    "recipes": [],
    "links": [],
}


def _merge(base: dict, over: dict) -> dict:
    out = dict(base)
    for k, v in over.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: str | os.PathLike | None) -> dict:
    cfg: dict = dict(DEFAULTS)
    if path and Path(path).exists():
        with open(path, "rb") as fh:
            cfg = _merge(DEFAULTS, tomllib.load(fh))
    for (section, key), env in ENV_OVERRIDES.items():
        if os.environ.get(env):
            cfg.setdefault(section, {})[key] = os.environ[env]
    base = Path(path).resolve().parent if path else Path.cwd()
    cfg["_config_dir"] = str(base)
    db = Path(cfg["core"]["database"])
    cfg["core"]["database"] = str(db if db.is_absolute() else base / db)
    return cfg
