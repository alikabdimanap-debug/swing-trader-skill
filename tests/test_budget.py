import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import load

size = load("swing-budget", "size")


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = size.main(args)
    return code, out.getvalue(), err.getvalue()


class BudgetTests(unittest.TestCase):
    def test_sizes_gtc_bracket_within_10000_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan_p = os.path.join(tmp, "plan.json")
            orders_p = os.path.join(tmp, "orders.json")
            with open(plan_p, "w") as fh:
                json.dump({
                    "symbol": "NVDA", "entry": 100.0, "stop": 95.0, "target": 110.0,
                    "entry_date": "2026-10-16", "max_hold_days": 15, "exit_by_date": "2026-11-06",
                }, fh)
            # risk_ps = $5 -> max_loss $100 allows 20 shares ($2000 <= $2500 max_order / 25% of $10k)
            code, out, err = run(["--plan", plan_p, "--config", "/nonexistent.json", "--portfolio", "/nonexistent.json",
                                  "--write", "--out", orders_p, "--json"])
            self.assertEqual(code, 0, err)
            doc = json.loads(out)
            o = doc["orders"][0]
            self.assertEqual(o["qty"], 20)
            self.assertEqual(o["time_in_force"], "gtc")
            self.assertEqual(o["order_class"], "bracket")
            self.assertEqual(o["plan"]["deciding_limit"], "max_loss_per_trade_usd")
            self.assertTrue(os.path.isfile(orders_p))

    def test_uses_live_portfolio_cash_and_caps_position(self):
        plan = {"symbol": "AAPL", "entry": 200.0, "stop": 198.0, "target": 204.0}
        # max_loss $100 / $2 = 50 sh ($10k), max_position_pct 25% = $2500, max_order_usd = $2000 -> 10 shares
        cfg = dict(size.DEFAULT_CONFIG, max_order_usd=2000)
        pf = {"cash": 4000.0, "equity": 10000.0, "positions": []}
        o, summary = size.size_plan(plan, cfg, pf)
        self.assertEqual(o["qty"], 10)
        self.assertEqual(summary["deciding_limit"], "max_order_usd")

    def test_refuses_when_one_share_exceeds_max_loss(self):
        plan = {"symbol": "EXP", "entry": 500.0, "stop": 350.0, "target": 800.0}
        with self.assertRaises(size.SizeError):
            size.size_plan(plan, size.DEFAULT_CONFIG, None)


if __name__ == "__main__":
    unittest.main()
