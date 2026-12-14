import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from _load import FIX, load

scan = load("swing-scanner", "scan")
entry = load("swing-entry", "entry")
exit_mod = load("swing-exit", "exit")
tm = load("swing-timemachine", "timemachine")
budget = load("swing-budget", "size")
risk = load("swing-risk", "check")
broker = load("swing-broker", "ticket")
alerts = load("swing-alerts", "alerts")

SWING_DIR = os.path.join(FIX, "swing")
NOW = "2026-10-16 16:05"


def run_mod(mod, args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(args)
    return code, out.getvalue(), err.getvalue()


class BrokerAndPipelineTests(unittest.TestCase):
    def test_end_to_end_swing_pipeline_with_paper_local_execute_and_close(self):
        with tempfile.TemporaryDirectory() as tmp:
            tdir = os.path.join(tmp, "trader")
            os.makedirs(tdir)
            cfg_p = os.path.join(tdir, "config.json")
            wl_p = os.path.join(tdir, "watchlist.json")
            entry_p = os.path.join(tdir, "entry.json")
            plan_p = os.path.join(tdir, "plan.json")
            tm_p = os.path.join(tdir, "timemachine.json")
            orders_p = os.path.join(tdir, "orders.json")
            risk_p = os.path.join(tdir, "risk.json")
            state_p = os.path.join(tdir, "broker_state.json")
            pf_p = os.path.join(tdir, "portfolio.json")
            journal_p = os.path.join(tdir, "trade_journal.json")
            alerts_p = os.path.join(tdir, "alerts.json")

            with open(cfg_p, "w") as fh:
                json.dump(budget.DEFAULT_CONFIG, fh)

            # 1. Scanner
            code, _, err = run_mod(scan, [
                "daily", "--offline", SWING_DIR, "--now", NOW,
                "--setup", "breakout_20d", "--out", wl_p,
            ])
            self.assertEqual(code, 0, err)

            # 2. Entry
            code, _, err = run_mod(entry, [
                "check", "BRKOUT", "--setup", "breakout", "--offline", SWING_DIR,
                "--now", NOW, "--write", "--out", entry_p,
            ])
            self.assertEqual(code, 0, err)

            # 3. Exit
            code, _, err = run_mod(exit_mod, [
                "plan", "--entry-file", entry_p, "--config", cfg_p,
                "--stop", "swing-low", "--target", "2R",
                "--offline", SWING_DIR, "--now", NOW, "--write", "--out", plan_p,
            ])
            self.assertEqual(code, 0, err)

            # 4. Time Machine
            code, _, err = run_mod(tm, [
                "run", "--plan", plan_p, "--replays", "400", "--offline", SWING_DIR,
                "--now", NOW, "--write", "--out", tm_p,
            ])
            self.assertEqual(code, 0, err)

            # 5. Budget
            code, _, err = run_mod(budget, [
                "--plan", plan_p, "--config", cfg_p, "--portfolio", pf_p,
                "--write", "--out", orders_p,
            ])
            self.assertEqual(code, 0, err)

            # 6. Risk
            code, _, err = run_mod(risk, [
                "--orders", orders_p, "--config", cfg_p, "--portfolio", pf_p,
                "--state", state_p, "--out", risk_p, "--now", NOW,
            ])
            self.assertEqual(code, 0, err)

            # 7. Broker show -> READY, cannot execute before approve
            code, show_out, err = run_mod(broker, [
                "show", "--orders", orders_p, "--risk", risk_p, "--state", state_p,
                "--config", cfg_p, "--portfolio", pf_p, "--json",
            ])
            self.assertEqual(code, 0, err)
            tinfo = json.loads(show_out)["tickets"][0]
            self.assertEqual(tinfo["status"], "READY")

            code, _, _ = run_mod(broker, [
                "execute-local", "--orders", orders_p, "--risk", risk_p, "--state", state_p,
                "--config", cfg_p, "--portfolio", pf_p, "--journal", journal_p,
            ])
            self.assertEqual(code, 2)  # not approved yet

            # Approve with explicit yes
            qty = tinfo["order"]["qty"]
            code, _, err = run_mod(broker, [
                "approve", "--index", "0", "--reply", "yes buy %s BRKOUT" % qty,
                "--orders", orders_p, "--risk", risk_p, "--state", state_p,
            ])
            self.assertEqual(code, 0, err)

            # Execute local
            code, _, err = run_mod(broker, [
                "execute-local", "--index", "0", "--orders", orders_p, "--risk", risk_p,
                "--state", state_p, "--config", cfg_p, "--portfolio", pf_p,
                "--journal", journal_p, "--now", NOW,
            ])
            self.assertEqual(code, 0, err)

            with open(pf_p) as fh:
                pf = json.load(fh)
            self.assertEqual(len(pf["positions"]), 1)
            self.assertEqual(pf["positions"][0]["symbol"], "BRKOUT")
            self.assertLess(pf["cash"], 10000.0)

            # 8. Alerts from plan
            code, _, err = run_mod(alerts, [
                "add", "--from-plan", "--plan", plan_p, "--rules", alerts_p,
            ])
            self.assertEqual(code, 0, err)
            with open(alerts_p) as fh:
                adoc = json.load(fh)
            self.assertGreaterEqual(len(adoc["rules"]), 3)

            # 9. Close position at target & check trade journal
            target_px = pf["positions"][0]["target"]
            code, _, err = run_mod(broker, [
                "close", "BRKOUT", "--price", str(target_px), "--reason", "target",
                "--portfolio", pf_p, "--journal", journal_p, "--state", state_p, "--now", "2026-10-23",
            ])
            self.assertEqual(code, 0, err)
            with open(pf_p) as fh:
                pf_after = json.load(fh)
            self.assertEqual(pf_after["positions"], [])
            self.assertGreater(pf_after["equity"], 10000.0)
            with open(journal_p) as fh:
                jdoc = json.load(fh)
            self.assertEqual(len(jdoc["trades"]), 1)
            self.assertAlmostEqual(jdoc["trades"][0]["r_multiple"], 2.0, places=1)


if __name__ == "__main__":
    unittest.main()
