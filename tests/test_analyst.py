import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

facts = load("swing-analyst", "facts")
DIR = os.path.join(FIX, "swing-analyst")


def companyfacts(cik):
    with open(os.path.join(DIR, "companyfacts-CIK%s.json" % cik)) as fh:
        return json.load(fh)


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = facts.main(args)
    return code, out.getvalue(), err.getvalue()


class AnalystTests(unittest.TestCase):
    def test_apple_quarters_and_ttm(self):
        r = facts.analyse(companyfacts("0000320193"), quarters=8)
        q = r["rows"][0]
        self.assertEqual(q["end"], "2026-06-27")
        self.assertEqual(q["revenue_yoy"], 16.4)
        self.assertEqual(r["ttm"]["eps_diluted"], 8.71)

    def test_filings_and_earnings_estimate(self):
        with open(os.path.join(DIR, "submissions-CIK0000320193.json")) as fh:
            sub = json.load(fh)
        f = facts.latest_filings(sub, "0000320193", facts.Fetcher(offline=DIR))
        self.assertEqual(f["report"]["form"], "10-Q")
        est = f["earnings_estimate"]
        self.assertIsNotNone(est)
        self.assertIn("estimated_next_date", est)
        self.assertIn("Estimate (+90d", est["note"])

    def test_metrics_and_json_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "metrics.json")
            code, out, err = run(["AAPL", "KO", "--offline", DIR, "--metrics", path])
            self.assertEqual(code, 0, err)
            with open(path) as fh:
                data = json.load(fh)
            self.assertEqual(sorted(c["ticker"] for c in data["companies"]), ["AAPL", "KO"])


if __name__ == "__main__":
    unittest.main()
