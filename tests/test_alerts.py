import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

alerts = load("swing-alerts", "alerts")
DIR = os.path.join(FIX, "swing-alerts")


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = alerts.main(args)
    return code, out.getvalue(), err.getvalue()


class AlertsTests(unittest.TestCase):
    def test_rules_from_swing_plan_includes_time_stop_and_earnings(self):
        plan = {
            "symbol": "NVDA", "stop": 135.0, "target": 157.5,
            "exit_by_date": "2026-11-06", "earnings_date": "2026-11-12",
        }
        rules = alerts.rules_from_plan(plan)
        types = {r["id"]: r for r in rules}
        self.assertEqual(types["nvda-plan-stop"]["type"], "stop")
        self.assertEqual(types["nvda-plan-target"]["type"], "target")
        self.assertEqual(types["nvda-time-stop"]["type"], "on_date")
        self.assertEqual(types["nvda-time-stop"]["date"], "2026-11-06")
        self.assertEqual(types["nvda-earnings-warn"]["date"], "2026-11-10")

    def test_close_below_only_rings_after_market_close(self):
        rules = [{"id": "aapl-trail", "symbol": "AAPL", "type": "close_below", "price": 250.0}]
        quotes = {"AAPL": {"price": 240.0}}
        # Mid-day (open) -> should NOT ring
        st_open = alerts.market_status(alerts.parse_now("2026-10-19 11:00"))
        rings, state = alerts.evaluate(rules, quotes, st_open, {}, alerts.parse_now("2026-10-19 11:00"))
        self.assertEqual(rings, [])
        # After close -> rings once
        st_closed = alerts.market_status(alerts.parse_now("2026-10-19 16:05"))
        rings2, state2 = alerts.evaluate(rules, quotes, st_closed, state, alerts.parse_now("2026-10-19 16:05"))
        self.assertEqual(len(rings2), 1)
        self.assertIn("close_below", rings2[0]["message"])

    def test_on_date_rings_once(self):
        rules = [{"id": "ts", "symbol": "NVDA", "type": "on_date", "date": "2026-10-19", "label": "time-stop"}]
        st = alerts.market_status(alerts.parse_now("2026-10-19 10:00"))
        rings, state = alerts.evaluate(rules, {}, st, {}, alerts.parse_now("2026-10-19 10:00"))
        self.assertEqual(len(rings), 1)
        rings_again, _ = alerts.evaluate(rules, {}, st, state, alerts.parse_now("2026-10-20 10:00"))
        self.assertEqual(rings_again, [])

    def test_offline_quote_writes_prices_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            pfile = os.path.join(tmp, "prices.json")
            code, _, err = run(["quote", "AAPL", "--offline", DIR, "--now", "2026-10-19 10:15",
                                "--write", pfile, "--json"])
            self.assertEqual(code, 0, err)
            with open(pfile) as fh:
                doc = json.load(fh)
            self.assertIn("AAPL", doc["prices"])


if __name__ == "__main__":
    unittest.main()
