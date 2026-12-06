"""Discord alerts through an incoming webhook (Server Settings → Integrations → Webhooks)."""
from __future__ import annotations

import logging
import time

from ..core import http
from ..core.db import DB
from ..core.models import Alert

log = logging.getLogger("gameops.discord")
SEV_RANK = {"info": 0, "warning": 1, "critical": 2}
SEV_COLOR = {"info": 0x257DE0, "warning": 0xFBB315, "critical": 0xDC3C3D}
SEV_ICON = {"info": "🔎", "warning": "⚠️", "critical": "🚨"}


def send(cfg: dict, db: DB, alerts: list[tuple[int, Alert]], labels: dict[str, str]) -> int:
    """Post alerts at/above discord.min_severity as embeds. Without a webhook URL, logs them (dry run)."""
    d = cfg["discord"]
    floor = SEV_RANK.get(d.get("min_severity", "warning"), 1)
    todo = [(i, a) for i, a in alerts if SEV_RANK.get(a.severity, 0) >= floor][: int(d.get("max_per_run", 10))]
    if not todo:
        return 0
    url = d.get("webhook_url")
    if not url:
        for _, a in todo:
            log.info("[discord dry-run] %s %s | %s", SEV_ICON[a.severity], a.title, a.message.replace("\n", " "))
        return 0
    sent = 0
    for chunk in (todo[i:i + 10] for i in range(0, len(todo), 10)):   # Discord: max 10 embeds/message
        embeds = [{"title": f"{SEV_ICON[a.severity]} {a.title}"[:256], "description": a.message[:2000],
                   "color": SEV_COLOR[a.severity],
                   "footer": {"text": f"GameOps · {labels.get(a.market, a.market)} · {a.kind}"},
                   "timestamp": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())} for _, a in chunk]
        try:
            http.request_json(url, method="POST", payload={"username": "GameOps", "embeds": embeds})
            for i, _ in chunk:
                db.mark_notified(i)
            sent += len(chunk)
        except http.HttpError as e:
            log.error("Discord webhook failed: %s", e)
    return sent
