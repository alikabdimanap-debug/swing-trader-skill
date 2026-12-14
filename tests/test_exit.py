import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

exit_mod = load("swing-exit", "exit")
SWING_DIR = os.path.join(FIX, "swing")
NOW = "2026-10-16 16:05"


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = exit_mod.main(args)
    return code, out.getvalue(), err.getvalue()


class ExitTests(unittest.TestCase):
    def test_plan_swing_low_and_2r_with_holidays(self):
        # Entry on 2026-11-24 + 5 trading days skips 2026-11-26 (Thanksgiving) -> 2026-12-02
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "plan.json")
            code, out, err = run([
                "plan", "--symbol", "BRKOUT", "--entry", "121.80", "--entry-date", "2026-11-24",
                "--stop", "swing-low", "--target", "2R", "--max-hold-days", "5",
                "--trail", "ema20", "--offline", SWING_DIR, "--now", NOW,
                "--write", "--out", out_path, "--json",
            ])
            self.assertEqual(code, 0, err)
            plan = json.loads(out)
            self.assertEqual(plan["time_in_force"], "gtc")
            self.assertEqual(plan["reward_risk"], 2.0)
            self.assertLess(plan["stop"], plan["entry"])
            self.assertGreater(plan["target"], plan["entry"])
            self.assertEqual(plan["exit_by_date"], "2026-12-02")
            self.assertEqual(plan["trail_rule"], "ema20")

    def test_before_earnings_clamps_exit_date(self):
        code, out, err = run([
            "plan", "--symbol", "BRKOUT", "--entry", "121.80", "--entry-date", "2026-10-16",
            "--stop", "atr:1.5", "--target", "3R", "--max-hold-days", "15",
            "--earnings", "2026-10-26", "--before-earnings",
            "--offline", SWING_DIR, "--now", NOW, "--json",
        ])
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        self.assertEqual(plan["earnings_date"], "2026-10-26")
        self.assertEqual(plan["exit_by_date"], "2026-10-23")  # 1 trading day before Monday Oct 26
        self.assertEqual(plan["max_hold_days"], 5)

    def test_ema20_and_pct_stops(self):
        for stop_rule in ("ema20", "ema50", "pct:4", "price:115.00"):
            code, out, err = run([
                "plan", "--symbol", "BRKOUT", "--entry", "121.80", "--entry-date", "2026-10-16",
                "--stop", stop_rule, "--target", "2R", "--offline", SWING_DIR, "--now", NOW, "--json",
            ])
            self.assertEqual(code, 0, err)
            p = json.loads(out)
            self.assertLess(p["stop"], 121.80)


if __name__ == "__main__":
    unittest.main()
