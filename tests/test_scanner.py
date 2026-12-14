import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

scan = load("swing-scanner", "scan")
SWING_DIR = os.path.join(FIX, "swing")
SYMDIR = os.path.join(FIX, "swing-scanner", "symdir")
NOW = "2026-10-16 16:05"


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = scan.main(args)
    return code, out.getvalue(), err.getvalue()


class ScannerTests(unittest.TestCase):
    def test_universe_offline(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "universe.txt")
            code, out, err = run(["universe", "--offline", SYMDIR, "--out", out_path, "--json"])
            self.assertEqual(code, 0, err)
            doc = json.loads(out)
            self.assertGreater(doc["count"], 0)
            self.assertTrue(os.path.isfile(out_path))

    def test_daily_detects_all_swing_setups(self):
        with tempfile.TemporaryDirectory() as tmp:
            wl = os.path.join(tmp, "watchlist.json")
            code, out, err = run([
                "daily", "--offline", SWING_DIR, "--now", NOW,
                "--min-price", "5", "--min-volume", "100000",
                "--out", wl, "--json",
            ])
            self.assertEqual(code, 0, err)
            doc = json.loads(out)
            by_sym = {h["symbol"]: h for h in doc["hits"]}
            self.assertIn("breakout_20d", by_sym["BRKOUT"]["setups"])
            self.assertEqual(by_sym["BRKOUT"]["suggested_hold_days"], 15)
            self.assertIn("pullback_ema20", by_sym["PULL20"]["setups"])
            self.assertEqual(by_sym["PULL20"]["suggested_hold_days"], 7)
            self.assertIn("pullback_ema50", by_sym["PULL50"]["setups"])
            self.assertIn("bull_flag", by_sym["FLAG"]["setups"])
            self.assertIn("vcp_tight", by_sym["FLAG"]["setups"])
            self.assertIn("oversold_bounce", by_sym["OVERSD"]["setups"])
            self.assertEqual(by_sym["OVERSD"]["suggested_hold_days"], 7)

    def test_setup_filter_and_trend_filter(self):
        code, out, err = run([
            "daily", "--offline", SWING_DIR, "--now", NOW,
            "--setup", "oversold_bounce", "--no-write", "--json",
        ])
        self.assertEqual(code, 0, err)
        syms = [h["symbol"] for h in json.loads(out)["hits"]]
        self.assertEqual(syms, ["OVERSD"])


if __name__ == "__main__":
    unittest.main()
