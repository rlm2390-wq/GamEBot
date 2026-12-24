"""Run: python -m unittest -v"""
import tempfile
import time
import unittest
from pathlib import Path

from gameops.analytics import alert_engine, metrics, profit
from gameops.core import config as config_mod
from gameops.core.db import DB
from gameops.core.models import Quote
from gameops.games.gods_unchained import GodsUnchained
from gameops.games.pixels import Pixels
from gameops.notifications import discord_bot

DAY = 86400


class FakeCtx:
    def __init__(self, cfg):
        self.config = cfg

    def key(self, _):
        return ""

    def usd(self, cg):
        return {"immutable-x": 0.0755, "gods-unchained": 0.016, "ethereum": 3000.0}.get(cg)

    def token_prices(self, ids):
        return {i: {"usd": 1.0} for i in ids}


def q(price, item="card:1", name="Demogorgon", sell=None, cur="USD", rate=1.0, market="gods_unchained"):
    return Quote(market=market, item_id=item, name=name, currency=cur, buy=price, sell=sell, usd_rate=rate, category="card")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg = config_mod.load(None)
        self.db = DB(str(Path(self.tmp.name) / "t.db"))
        self.t0 = 1_700_000_000

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def seed(self, prices, step=3600, **kw):
        for i, p in enumerate(prices):
            self.db.add_quotes([q(p, **kw)], self.t0 + i * step)
        return self.t0 + len(prices) * step


class TestDatabase(Base):
    def test_spec_tables_fill(self):
        self.seed([100, 101])
        rows = self.db.q("SELECT game, asset_name, asset_id, current_price FROM assets")
        self.assertEqual([tuple(r.values()) for r in rows], [("gods_unchained", "Demogorgon", "card:1", 101.0)])
        self.assertEqual(self.db.q("SELECT COUNT(*) n FROM price_history")[0]["n"], 2)


class TestAlertEngine(Base):
    def test_up_20pct_vs_24h(self):
        ts = self.seed([100] * 30)
        kinds = {a.kind for a in alert_engine.detect_changes(self.db, [q(124)], self.cfg, ts)}
        self.assertIn("up_pct", kinds)

    def test_no_alert_on_small_move(self):
        ts = self.seed([100] * 30)
        self.assertEqual(alert_engine.detect_changes(self.db, [q(101)], self.cfg, ts), [])

    def test_weekly_low_and_cooldown(self):
        ts = self.seed([100 + (i % 3) for i in range(24 * 5)])
        a = alert_engine.detect_changes(self.db, [q(95)], self.cfg, ts)
        self.assertIn("weekly_low", {x.kind for x in a})
        for x in a:
            self.db.add_alert(x, ts)
        again = alert_engine.detect_changes(self.db, [q(94)], self.cfg, ts + 900)
        self.assertNotIn("weekly_low", {x.kind for x in again})

    def test_number_format_never_scientific(self):
        self.assertEqual(alert_engine._fmt(0.00000605064), "0.00000605")
        self.assertEqual(alert_engine._fmt(1234.5), "1,234")


class TestProfit(Base):
    def test_craft_and_spread(self):
        ts = self.seed([8], sell=14, item="ore", name="Iron Ore", market="pixels")
        self.db.add_quotes([q(2, item="wood", name="Wood", market="pixels"),
                            q(20, item="sword", name="Sword", sell=20, market="pixels")], ts)
        cfg = {**self.cfg, "recipes": [{"name": "Sword", "market": "pixels", "minutes": 60,
                                        "inputs": [{"item": "ore", "qty": 1}, {"item": "wood", "qty": 3}],
                                        "output": {"item": "sword", "qty": 1}}]}
        res = profit.scan(self.db, cfg, ts)
        craft = res["crafts"][0]
        self.assertAlmostEqual(craft["cost"], 14)      # 8 + 3*2
        self.assertAlmostEqual(craft["profit"], 6)     # "Crafting cost $14, market value $20, profit $6"
        spread = next(x for x in res["spreads"] if x["item_id"] == "ore")
        self.assertAlmostEqual(spread["margin_pct"], 75)   # Buy 8, Sell 14
        kinds = {a.kind for a in profit.opportunity_alerts(self.db, res, cfg, ts)}
        self.assertEqual(kinds, {"spread", "craft"})

    def test_metrics(self):
        ts = self.seed([100] * 24 + [110])
        m = next(r for r in metrics.compute(self.db, ts) if r["asset_id"])
        self.assertAlmostEqual(m["gain_24h"], 10, places=5)


class TestGodsUnchained(unittest.TestCase):
    def test_parse_stack_bundle(self):
        # Shape and numbers from a live API response (Demogorgon, Meteorite), 2026-12-06.
        bundle = {"stack": {"stack_id": "s1", "name": "Demogorgon",
                            "attributes": [{"trait_type": "Quality", "value": "Meteorite"}, {"trait_type": "Proto", "value": 94}]},
                  "stack_count": 3875,
                  "market": {"floor_listing": {"price_details": {
                                 "token": {"type": "NATIVE", "symbol": "IMX", "decimals": None},
                                 "amount": "178174311926605500000", "fee_inclusive_amount": "192428256880733940000",
                                 "converted_prices": {"USD": "14.53"}}},
                             "top_bid": {"price_details": {
                                 "token": {"type": "ERC20", "symbol": "GODS", "decimals": 18},
                                 "amount": "219780219780000000000", "fee_inclusive_amount": "237362637362400000000",
                                 "converted_prices": {"USD": "3.79"}}},
                             "last_trade": None}}
        out = GodsUnchained({}, FakeCtx({}))._quote(bundle)
        self.assertEqual(out.name, "Demogorgon (Meteorite)")
        self.assertEqual(out.currency, "USD")
        self.assertAlmostEqual(out.buy, 14.53)
        self.assertAlmostEqual(out.sell, 3.79 * 219.78021978 / 237.3626373624, places=4)
        self.assertAlmostEqual(out.extra["floor_native"], 192.42825688, places=4)
        self.assertEqual(out.volume, 3875)


    def test_bad_api_conversion_falls_back_to_coingecko(self):
        pd = {"token": {"type": "ERC20", "symbol": "ETH", "decimals": 18},
              "amount": "100000000000000000", "fee_inclusive_amount": "100000000000000000",
              "converted_prices": {"USD": "186.0"}}    # 0.1 ETH at a broken rate (true: $300)
        self.assertAlmostEqual(GodsUnchained({}, FakeCtx({}))._usd(pd, fee_inclusive=True), 300.0)


class TestLockstep(Base):
    def test_identical_moves_collapse_to_one_info_alert(self):
        for item in ("a", "b"):
            self.seed([100] * 30, item=item, name=item.upper())
        ts = self.t0 + 30 * 3600
        out = alert_engine.detect_changes(self.db, [q(62, item="a", name="A"), q(62, item="b", name="B")], self.cfg, ts)
        self.assertNotIn("jump", {x.kind for x in out})
        self.assertIn("lockstep", {x.kind for x in out})
        self.assertTrue(all(x.severity == "info" for x in out if x.kind == "lockstep"))


class TestPixelsCsv(unittest.TestCase):
    def test_manual_csv(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "p.csv").write_text("item_id,name,buy,sell,volume\npopberry,Popberry,80,70,40\n")
            p = Pixels({"manual_csv": "p.csv", "tokens": {}}, FakeCtx({"_config_dir": d}))
            out = p.collect()
        self.assertEqual(out[0].item_id, "popberry")
        self.assertEqual(out[0].currency, "COINS")
        self.assertAlmostEqual(out[0].usd(80), 80 * 1.10 / 5_000_000)


class TestWoW(unittest.TestCase):
    def test_summarize_commodities(self):
        from gameops.games.wow import summarize_commodities
        auctions = [{"item": {"id": 1}, "quantity": 1, "unit_price": 10_000},       # 1g, a lone cheap unit
                    {"item": {"id": 1}, "quantity": 99, "unit_price": 50_000},      # 5g
                    {"item": {"id": 2}, "quantity": 5, "unit_price": 1_000_000},
                    {"item": {"id": 2}, "unit_price": 0}]                           # junk row ignored
        s = summarize_commodities(auctions, depth_pct=10)
        self.assertAlmostEqual(s[1]["floor"], 1.0)
        self.assertAlmostEqual(s[1]["depth"], (1 * 1 + 9 * 5) / 10)   # cheapest 10 of 100 units
        self.assertEqual(s[1]["quantity"], 100)
        self.assertEqual(s[2]["listings"], 1)
        self.assertAlmostEqual(s[2]["depth"], 100.0)

    def test_no_keys_skips(self):
        from gameops.games.wow import WoW
        self.assertEqual(WoW({}, FakeCtx({})).collect(), [])


class TestBot(Base):
    def test_commands(self):
        ts = self.seed([100] * 30)
        self.db.add_quotes([q(140)], ts)
        self.assertIn("Demogorgon", discord_bot.answer(self.db, self.cfg, "!topmovers"))
        self.assertIn("Demogorgon", discord_bot.answer(self.db, self.cfg, "!price demo"))
        self.assertIsNone(discord_bot.answer(self.db, self.cfg, "hello"))


if __name__ == "__main__":
    unittest.main()
