# GameOps

A read-only market monitor for game economies. One core, one plugin per game.
It pulls prices every 15 minutes into SQLite, fires alerts to Discord (and email),
finds opportunities, and tells you per game whether it's worth your time **before**
you build any automation.

GameOps never holds wallet keys, never signs transactions and never acts in a game.

```
GameOps
├── core/           scheduler, database (SQLAlchemy), config, HTTP, demo data
├── games/          gods_unchained · axie · pixels · chain_fees   ← add game #4 here
├── notifications/  Discord webhook · Discord bot (!commands) · email
├── analytics/      alert engine · metrics (gains, MA, volatility) · ROI/arbitrage scanner · wallets
└── dashboard/      stopgap local dashboard (FastAPI + React later)
```

## Quick start (Python 3.11+)

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp config.example.toml config.toml                   # edit watchlist, add webhook
python -m gameops collect                            # one pull now
python -m gameops run                                # every 15 min, forever
python -m gameops serve                              # dashboard: http://127.0.0.1:8050
```

See it with fake data first: `python -m gameops demo` then `python -m gameops --db demo.db serve`.
Everything in demo.db is simulated.

Other commands: `scan` (opportunities + verdicts as JSON), `export snapshot.html`,
`test-alert`, `bot` (needs `pip install discord.py`), `python -m unittest -v`.

Run it on a schedule instead of `run`: cron `*/15 * * * * cd ~/gameops && .venv/bin/python -m gameops collect`,
or Windows Task Scheduler every 15 minutes.

## Data sources (checked 2026-12-06)

| Game | Prices from | Key needed | Status |
|---|---|---|---|
| Gods Unchained | Immutable zkEVM orderbook `api.immutable.com/v1/chains/imtbl-zkevm-mainnet/search/stacks` (floor, top bid, last trade, with USD conversions) | No | **Verified live** |
| Gods Unchained | `api.godsunchained.com/v0` | No | Card metadata only (protos, decks). No prices, so not used for prices |
| Axie | Sky Mavis GraphQL `api-gateway.skymavis.com/graphql/axie-marketplace` (Axie floor, ERC-1155 item floors) | Yes, free Sky Mavis key | Query shapes from open-source axie-tools; not run live yet |
| Pixels | No public item API found. Use `data/pixels_prices.csv` or map a JSON URL you find | — | PIXEL token price works |
| World of Warcraft | Battle.net API: region commodities auction house (`/data/wow/auctions/commodities`, hourly) and WoW Token price; gold valued at $20 per token | Yes, free Battle.net client id + secret | Built 2026-12-24; not run live yet (no keys) |
| Tokens | CoinGecko `simple/price` (pixels, axie-infinity, smooth-love-potion, gods-unchained, ronin, immutable-x) | Optional | Standard public API |
| Fees, wallets | Public JSON-RPC: Ronin `api.roninchain.com/rpc`, Immutable `rpc.immutable.com` | No | Gas units per action are estimates |

GU card contract on zkEVM: `0x06d92B637dFCdF95a2FaBa04EF22b2a096029b69`.

## Alerts

* `up_pct` / `down_pct`: price moved ≥ 20% vs 24h ago
* `weekly_high` / `weekly_low`: broke its 7-day range
* `jump`: sudden move since the previous poll (or a statistical outlier)
* `spread`, `craft`, `dip`, `arbitrage`: opportunities from the scanner

Thresholds and cooldowns live in `config.toml`. Without a webhook, alerts are logged (dry run).

## "Is it worth it?"

Each game gets a weekly verdict (Promising / Watch / Not yet) from: opportunities over your
thresholds, best live spread and craft margin, market depth, game-token trend, and a
dollars-per-hour floor (`min_usd_per_hour`). A 60% craft margin that pays $0.0001/hour is
flagged as not worth it. It's a heuristic to decide where to look harder, not financial advice.

## Database

`assets` (latest price per asset), `price_history` (every pull), `alerts`,
plus `metrics`, `balances`, `runs`. SQLite by default; set `core.database` to a SQLAlchemy URL to move.

## Adding a game

1. `gameops/games/mygame.py`: subclass `Plugin`, set `name`/`label`, return `Quote`s from `collect()`.
2. Register it in `gameops/games/__init__.py`.
3. Add `[plugins.mygame]` to config. Everything else (storage, alerts, scanner, dashboard, bot) works unchanged.
