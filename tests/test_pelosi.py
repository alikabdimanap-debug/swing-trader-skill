import datetime
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

ptr = load("swing-pelosi", "ptr")
DIR = os.path.join(FIX, "swing-pelosi")
ZIP = os.path.join(DIR, "2026FD.zip")


def text(name):
    with open(os.path.join(DIR, name), encoding="utf-8") as fh:
        return fh.read()


def run(args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = ptr.main(args)
    return code, out.getvalue(), err.getvalue()


class PelosiTests(unittest.TestCase):
    def test_index_and_member_select(self):
        rows = ptr.load_index(2026, offline=ZIP)
        hers = ptr.select(rows, ["pelosi"])
        self.assertEqual([r["doc_id"] for r in hers], ["20035553", "20035143", "20034836", "20033725"])

    def test_parse_ptr_and_swing_portfolio_symbol(self):
        rep = ptr.parse_ptr_text(text("ptr-20035143.txt"))
        self.assertEqual(rep["doc_id"], "20035143")
        self.assertEqual(len(rep["rows"]), 7)
        with tempfile.TemporaryDirectory() as tmp:
            pf = os.path.join(tmp, "portfolio.json")
            with open(pf, "w") as fh:
                json.dump({"positions": [{"symbol": "NVDA", "qty": 5}]}, fh)
            args = ptr._parser().parse_args(["parse", os.path.join(DIR, "ptr-20035143.txt"), "--portfolio", pf])
            self.assertIn("NVDA", ptr.watchlist(args))

    def test_new_alerts_once(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "pelosi.json")
            base = ["new", "--member", "pelosi", "--offline", ZIP, "--year", "2026",
                    "--state", state, "--portfolio", os.path.join(tmp, "none.json")]
            code, out, _ = run(base + ["--today", "2026-10-13"])
            self.assertEqual(code, 0)
            self.assertIn("20035553", out)
            code, out, _ = run(base + ["--today", "2026-10-13"])
            self.assertEqual(code, 1)


if __name__ == "__main__":
    unittest.main()
