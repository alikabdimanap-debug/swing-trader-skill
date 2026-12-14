import datetime
import unittest

from _load import load

risk = load("swing-risk", "check")
broker = load("swing-broker", "ticket")


def make_order(sym="NVDA", qty=20, entry=100.0, stop=95.0, target=110.0,
               exit_by="2026-11-06", earnings=None):
    return {
        "symbol": sym,
        "side": "buy",
        "qty": qty,
        "type": "market",
        "time_in_force": "gtc",
        "order_class": "bracket",
        "stop_loss_stop_price": stop,
        "take_profit_limit_price": target,
        "plan": {
            "entry": entry, "stop": stop, "target": target,
            "exit_by_date": exit_by, "earnings_date": earnings,
        },
    }


class RiskTests(unittest.TestCase):
    def test_fingerprint_matches_broker_exactly(self):
        o = make_order()
        self.assertEqual(risk.fingerprint(o), broker.fingerprint(o))

    def test_blocks_portfolio_heat_over_limit(self):
        # Equity 10,000 -> 6% max heat = $600. Existing positions have $550 heat.
        pf = {
            "cash": 5000.0,
            "equity": 10000.0,
            "positions": [
                {"symbol": "AAPL", "qty": 25, "entry": 100.0, "stop": 90.0},  # $250 risk
                {"symbol": "MSFT", "qty": 30, "entry": 100.0, "stop": 90.0},  # $300 risk
            ],
        }
        # New order risks $100 -> total $650 > $600
        res = risk.check_orders([make_order()], risk.DEFAULT_CONFIG, portfolio=pf, today_date=datetime.date(2026, 10, 16))
        r = res["results"][0]
        self.assertEqual(r["verdict"], "BLOCK")
        self.assertTrue(any("portfolio heat" in msg for msg in r["reasons"]))

    def test_blocks_max_open_positions(self):
        pf = {
            "cash": 6000.0,
            "equity": 10000.0,
            "positions": [
                {"symbol": s, "qty": 5, "entry": 100.0, "stop": 98.0}
                for s in ("A", "B", "C", "D", "E")
            ],
        }
        res = risk.check_orders([make_order(sym="NVDA")], risk.DEFAULT_CONFIG, portfolio=pf, today_date=datetime.date(2026, 10, 16))
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")
        self.assertTrue(any("max_open_positions" in msg for msg in res["results"][0]["reasons"]))

    def test_blocks_earnings_inside_hold_window(self):
        o = make_order(exit_by="2026-11-06", earnings="2026-11-03")
        res = risk.check_orders([o], risk.DEFAULT_CONFIG, today_date=datetime.date(2026, 10, 16))
        self.assertEqual(res["results"][0]["verdict"], "BLOCK")
        self.assertTrue(any("earnings guard" in msg for msg in res["results"][0]["reasons"]))

        # Allowed when allow_hold_through_earnings is true
        cfg = dict(risk.DEFAULT_CONFIG, allow_hold_through_earnings=True)
        res2 = risk.check_orders([o], cfg, today_date=datetime.date(2026, 10, 16))
        self.assertEqual(res2["results"][0]["verdict"], "PASS")

    def test_sell_exit_order_always_allowed(self):
        pf = {
            "cash": 1000.0, "equity": 10000.0,
            "positions": [{"symbol": "NVDA", "qty": 20, "entry": 100.0, "stop": 95.0}],
        }
        sell = {"symbol": "NVDA", "side": "sell", "qty": 20, "type": "market", "time_in_force": "gtc"}
        res = risk.check_orders([sell], risk.DEFAULT_CONFIG, portfolio=pf, today_date=datetime.date(2026, 10, 16))
        self.assertEqual(res["results"][0]["verdict"], "PASS")


if __name__ == "__main__":
    unittest.main()
