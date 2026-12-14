import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

entry = load("swing-entry", "entry")
SWING_DIR = os.path.join(FIX, "swing")
NOW = "2026-10-16 16:05"


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = entry.main(args)
    return code, out.getvalue(), err.getvalue()


class EntryTests(unittest.TestCase):
    def test_breakout_triggered_and_writes_entry_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            out_path = os.path.join(tmp, "entry.json")
            code, out, err = run([
                "check", "BRKOUT", "--setup", "breakout", "--offline", SWING_DIR,
                "--now", NOW, "--write", "--out", out_path, "--json",
            ])
            self.assertEqual(code, 0, err)
            res = json.loads(out)
            self.assertEqual(res["status"], "triggered")
            self.assertEqual(res["side"], "buy")
            self.assertEqual(res["entry_price"], 121.8)
            self.assertLessEqual(res["chase_pct"], 3.0)
            self.assertTrue(os.path.isfile(out_path))

    def test_extended_chase_protection(self):
        code, out, _ = run([
            "check", "EXTND", "--setup", "breakout", "--offline", SWING_DIR,
            "--now", NOW, "--max-chase-pct", "3.0", "--json",
        ])
        self.assertEqual(code, 1)
        res = json.loads(out)
        self.assertEqual(res["status"], "extended")
        self.assertGreater(res["chase_pct"], 3.0)

    def test_pullback_ema20_and_volume_gate(self):
        code, out, err = run([
            "check", "PULL20", "--setup", "pullback", "--ma", "20",
            "--offline", SWING_DIR, "--now", NOW, "--json",
        ])
        self.assertEqual(code, 0, err)
        res = json.loads(out)
        self.assertEqual(res["status"], "triggered")
        self.assertEqual(res["suggested_hold_days"], 7)

        # Require higher volume ratio than fixture has -> waiting
        code, out, _ = run([
            "check", "PULL20", "--setup", "pullback", "--ma", "20",
            "--min-vol-ratio", "3.0", "--offline", SWING_DIR, "--now", NOW, "--json",
        ])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "waiting")

    def test_hourly_interval(self):
        code, out, err = run([
            "check", "HOURLY", "--setup", "level", "--level", "100.80",
            "--interval", "1h", "--offline", SWING_DIR, "--now", "2026-10-16 16:05", "--json",
        ])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["status"], "triggered")


if __name__ == "__main__":
    unittest.main()
