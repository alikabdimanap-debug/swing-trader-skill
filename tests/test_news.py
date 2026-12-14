import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

news = load("swing-news", "news")
DIR = os.path.join(FIX, "swing-news")
NOW = "2026-10-14T00:00:00+00:00"


def raw(name):
    with open(os.path.join(DIR, name), "rb") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = news.main(args)
    return code, out.getvalue(), err.getvalue()


class Feeds(unittest.TestCase):
    def test_yahoo_rss(self):
        items = news.parse_rss(raw("yahoo-AAPL.xml"), "AAPL")
        self.assertEqual(len(items), 6)
        self.assertEqual(items[0]["title"], "Apple may have a way to dominate the smart home space")
        self.assertEqual(items[0]["time"], datetime.datetime(2026, 10, 13, 19, 46, 52, tzinfo=datetime.timezone.utc))

    def test_sec_atom_8k(self):
        items = news.parse_sec_atom(raw("sec-8-K-0000320193.xml"), "AAPL")
        self.assertEqual([i["form"] for i in items], ["8-K/A", "8-K", "8-K"])
        self.assertTrue(items[1]["important"])
        self.assertEqual(items[1]["items"], ["2.02", "9.01"])


class TaggingAndCheck(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = os.path.join(self.tmp.name, "state", "news.json")
        self.base = [
            "--offline", DIR, "--state", self.state, "--now", NOW,
            "--portfolio", os.path.join(self.tmp.name, "none.json"),
            "--watchlist", os.path.join(self.tmp.name, "none.json"),
            "--plan", os.path.join(self.tmp.name, "none.json"),
        ]

    def tearDown(self):
        self.tmp.cleanup()

    def test_new_items_once(self):
        code, out, err = run(["--tickers", "AAPL", "KO", "--hours", "24", "--json"] + self.base)
        self.assertEqual(code, 0, err)
        self.assertEqual(len(json.loads(out)["items"]), 10)
        code, out, _ = run(["--tickers", "AAPL", "KO", "--hours", "24"] + self.base)
        self.assertEqual(code, 1)
        self.assertIn("Nothing new.", out)

    def test_reads_swing_portfolio_symbol_key(self):
        pf = os.path.join(self.tmp.name, "portfolio.json")
        with open(pf, "w") as fh:
            json.dump({"positions": [{"symbol": "KO", "qty": 10}]}, fh)
        w = news.watch_from_files(pf, "/nonexistent.json", "/nonexistent.json")
        self.assertEqual(sorted(w), ["KO"])

    def test_no_tickers_returns_2(self):
        code, _, err = run(self.base)
        self.assertEqual(code, 2)
        self.assertIn("swing-scanner", err)


if __name__ == "__main__":
    unittest.main()
