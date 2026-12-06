"""Discord bot with chat commands (needs `pip install discord.py` and a bot token).

  !topmovers          biggest 24h gainers
  !biggestdrop        biggest 24h losers
  !price <name>       latest buy/sell, 24h/7d change for matching assets
  !worth              worth-it verdict per game
  !opps               top spreads / crafts right now

Create the bot at https://discord.com/developers/applications → Bot → Reset Token,
enable "Message Content Intent", invite it with the "Send Messages" permission,
then set [discord] bot_token or GAMEOPS_DISCORD_BOT_TOKEN. Alerts still go through the webhook.
"""
from __future__ import annotations

import logging
import time

from ..analytics import profit
from ..core.db import DB
from ..core.scheduler import labels

log = logging.getLogger("gameops.bot")


def _p(v, usd=True):
    if v is None:
        return "—"
    s = f"{v:,.2f}" if abs(v) >= 1 else f"{v:.6g}"
    return f"${s}" if usd else s


def _pct(v):
    return "—" if v is None else f"{v:+.1f}%"


def answer(db: DB, cfg: dict, content: str) -> str | None:
    """Pure function: command text in, reply text out (easy to test without Discord)."""
    pre = cfg["discord"].get("command_prefix", "!")
    if not content.startswith(pre):
        return None
    cmd, _, arg = content[len(pre):].strip().partition(" ")
    cmd, arg = cmd.lower(), arg.strip()
    now = db.max_ts() or int(time.time())
    names = labels(cfg)
    if cmd in ("topmovers", "biggestdrop"):
        mv = [m for m in profit.scan(db, cfg, now)["movers"] if m["chg_24h"] is not None]
        mv = mv[:10] if cmd == "topmovers" else sorted(mv, key=lambda m: m["chg_24h"])[:10]
        if not mv:
            return "Not enough history yet (need 24h of data)."
        head = "📈 Top movers (24h)" if cmd == "topmovers" else "📉 Biggest drops (24h)"
        return head + "\n" + "\n".join(
            f"`{_pct(m['chg_24h']):>7}` **{m['name']}** · {names.get(m['market'], m['market'])} · "
            f"{_p(m['price_usd']) if m['price_usd'] is not None else _p(m['price'], False) + ' ' + m['currency']}" for m in mv)
    if cmd == "price":
        if not arg:
            return f"Usage: `{pre}price <name>`"
        rows = [r for r in db.latest() if arg.lower() in r["name"].lower()][:8]
        if not rows:
            return f"No tracked asset matches “{arg}”."
        out = []
        for r in rows:
            p24 = db.price_at(r["market"], r["item_id"], now - 86400)
            p7 = db.price_at(r["market"], r["item_id"], now - 7 * 86400)
            cur = r["price_usd"] if r["price_usd"] is not None else r["price"]
            usd = r["price_usd"] is not None
            out.append(f"**{r['name']}** · {names.get(r['market'], r['market'])}\n"
                       f"Buy {_p(r['buy_usd'] if usd else r['buy'], usd)} · Sell {_p(r['sell_usd'] if usd else r['sell'], usd)}"
                       f"{'' if usd else ' ' + r['currency']} · 24h {_pct((cur - p24) / p24 * 100 if p24 and cur else None)}"
                       f" · 7d {_pct((cur - p7) / p7 * 100 if p7 and cur else None)}")
        return "\n".join(out)
    if cmd == "worth":
        res = profit.scan(db, cfg, now)
        cards = profit.scorecards(db, cfg, res, now)
        return "\n".join(f"**{names.get(c['market'], c['market'])}: {c['verdict']}** · {c['opportunities_7d']} signals/7d\n"
                         + " ".join(c["reasons"]) for c in cards) or "No data yet."
    if cmd == "opps":
        res = profit.scan(db, cfg, now)
        lines = [f"Spread {x['margin_pct']:.0f}% · **{x['name']}** buy {_p(x['buy'], False)} sell {_p(x['sell'], False)} {x['currency']}"
                 for x in res["spreads"][:5] if x["margin_pct"] > 0]
        lines += [f"Craft {x['margin_pct']:.0f}% · **{x['name']}** profit {_p(x['profit'], x['unit'] == 'USD')}"
                  for x in res["crafts"][:5] if x["margin_pct"] and x["margin_pct"] > 0]
        return "\n".join(lines) or "No positive opportunities right now."
    if cmd == "help":
        return f"`{pre}topmovers` `{pre}biggestdrop` `{pre}price <name>` `{pre}worth` `{pre}opps`"
    return None


def run(db_path: str, cfg: dict):
    try:
        import discord   # type: ignore
    except ImportError:
        raise SystemExit("The bot needs discord.py:  pip install discord.py")
    token = cfg["discord"].get("bot_token")
    if not token:
        raise SystemExit("Set [discord] bot_token or GAMEOPS_DISCORD_BOT_TOKEN first.")
    intents = discord.Intents.default()
    intents.message_content = True
    client = discord.Client(intents=intents)

    @client.event
    async def on_ready():
        log.info("bot online as %s", client.user)

    @client.event
    async def on_message(message):
        if message.author.bot:
            return
        db = DB(db_path)
        try:
            reply = answer(db, cfg, message.content)
        finally:
            db.close()
        if reply:
            await message.channel.send(reply[:1990])

    client.run(token, log_handler=None)
