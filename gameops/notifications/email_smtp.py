"""Email alerts over SMTP (e.g. Gmail with an app password). Off unless [email] enabled = true."""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage

from ..core.models import Alert
from .discord_webhook import SEV_RANK

log = logging.getLogger("gameops.email")


def send(cfg: dict, alerts: list[tuple[int, Alert]], labels: dict[str, str]) -> int:
    e = cfg.get("email") or {}
    if not e.get("enabled"):
        return 0
    floor = SEV_RANK.get(e.get("min_severity", "critical"), 2)
    todo = [a for _, a in alerts if SEV_RANK.get(a.severity, 0) >= floor]
    if not todo:
        return 0
    msg = EmailMessage()
    msg["Subject"] = f"GameOps: {len(todo)} alert{'s' if len(todo) > 1 else ''} · {todo[0].title}"[:200]
    msg["From"] = e.get("from_addr") or e.get("username")
    msg["To"] = ", ".join(e.get("to_addrs") or [])
    msg.set_content("\n\n".join(f"[{a.severity.upper()}] {labels.get(a.market, a.market)} · {a.title}\n{a.message}"
                                for a in todo) + "\n\n— GameOps (read-only market monitor)")
    try:
        with smtplib.SMTP(e["smtp_host"], int(e.get("smtp_port", 587)), timeout=30) as s:
            if e.get("starttls", True):
                s.starttls(context=ssl.create_default_context())
            if e.get("username"):
                s.login(e["username"], e.get("password", ""))
            s.send_message(msg)
        return len(todo)
    except (OSError, smtplib.SMTPException, KeyError) as ex:
        log.error("email failed: %s", ex)
        return 0
