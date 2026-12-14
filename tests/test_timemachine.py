import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

tm = load("swing-timemachine", "timemachine")
SWING_DIR = os.path.join(FIX, "swing")
NOW = "2026-10-16 16:05"


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = tm.main(args)
    return code, out.getvalue(), err.getvalue()


class TimeMachineTests(unittest.TestCase):
    def test_overnight_gap_through_stop_produces_r_below_minus_one(self):
        # Single transition tuple with -10% overnight gap
        pool = [(0.90, 1.01, 0.99, 1.00)]
        import random
        out, r_val, exit_p, gap_stop, _ = tm.simulate_path(
            pool, random.Random(1), entry=100.0, stop=96.0, target=108.0, horizon=5
        )
        self.assertEqual(out, "stop")
        self.assertTrue(gap_stop)
        self.assertAlmostEqual(exit_p, 90.0, places=2)
        self.assertAlmostEqual(r_val, -2.5, places=2)  # (90 - 100) / (100 - 96) = -2.5R

    def test_gapper_fixture_models_gap_slippage_and_chart(self):
        with tempfile.TemporaryDirectory() as tmp:
            tm_out = os.path.join(tmp, "timemachine.json")
            code, out, err = run([
                "run", "--symbol", "GAPPER", "--entry", "100.0", "--stop", "96.5", "--target", "107.0",
                "--horizon", "15", "--replays", "1000", "--seed", "19",
                "--offline", SWING_DIR, "--now", NOW, "--write", "--out", tm_out, "--json",
            ])
            self.assertEqual(code, 0, err)
            doc = json.loads(out)
            mc = doc["monte_carlo"]
            self.assertGreater(mc["gap_stop_pct"], 0.0)
            self.assertLess(mc["avg_stop_r"], -1.0)
            self.assertEqual(len(doc["fan"]), 16)

            code2, chart_out, err2 = run(["chart", "--from", tm_out])
            self.assertEqual(code2, 0, err2)
            self.assertIn("GAPPER Swing Fan Chart", chart_out)

    def test_historical_replay_counts_trades(self):
        code, out, err = run([
            "run", "--symbol", "BRKOUT", "--entry", "121.80", "--stop", "116.00", "--target", "133.40",
            "--horizon", "15", "--replays", "500", "--offline", SWING_DIR, "--now", NOW, "--json",
        ])
        self.assertEqual(code, 0, err)
        hist = json.loads(out)["historical"]
        self.assertGreater(hist["trades"], 0)


if __name__ == "__main__":
    unittest.main()
