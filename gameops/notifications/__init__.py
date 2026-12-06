"""Notification channels. Add SMS etc. as another module and call it from dispatch()."""
from __future__ import annotations

from ..core.db import DB
from ..core.models import Alert
from . import discord_webhook, email_smtp


def dispatch(cfg: dict, db: DB, alerts: list[tuple[int, Alert]], labels: dict[str, str]) -> dict:
    return {"discord": discord_webhook.send(cfg, db, alerts, labels),
            "email": email_smtp.send(cfg, alerts, labels)}
