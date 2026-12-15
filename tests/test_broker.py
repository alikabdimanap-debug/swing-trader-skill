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

    def test_alpaca_order_payload_and_execute_alpaca_gates(self):
        order = {
            "symbol": "GE", "side": "buy", "qty": 4, "type": "market",
            "time_in_force": "gtc", "order_class": "bracket",
            "stop_loss_stop_price": 321.9, "take_profit_limit_price": 394.77,
        }
        payload = broker.alpaca_order_payload(order)
        self.assertEqual(payload["symbol"], "GE")
        self.assertEqual(payload["qty"], "4")
        self.assertEqual(payload["time_in_force"], "day")
        self.assertEqual(payload["order_class"], "bracket")
        self.assertEqual(payload["stop_loss"], {"stop_price": "321.9"})
        self.assertEqual(payload["take_profit"], {"limit_price": "394.77"})

        # With plan.entry present, market+gtc+bracket converts to marketable limit+gtc so legs never expire at EOD
        order_with_entry = dict(order, plan={"entry": 340.0})
        payload_gtc = broker.alpaca_order_payload(order_with_entry)
        self.assertEqual(payload_gtc["type"], "limit")
        self.assertEqual(payload_gtc["time_in_force"], "gtc")
        self.assertEqual(payload_gtc["limit_price"], "341.7")
        self.assertEqual(payload_gtc["order_class"], "bracket")

        with tempfile.TemporaryDirectory() as tmp:
            orders_p = os.path.join(tmp, "orders.json")
            risk_p = os.path.join(tmp, "risk.json")
            state_p = os.path.join(tmp, "state.json")
            cfg_p = os.path.join(tmp, "config.json")
            env_p = os.path.join(tmp, "alpaca.env")

            with open(orders_p, "w") as fh:
                json.dump({"orders": [order]}, fh)
            with open(env_p, "w") as fh:
                fh.write("ALPACA_API_KEY=PKTESTKEY123456\nALPACA_SECRET_KEY=SECRETTEST123456\nALPACA_PAPER_TRADE=true\n")

            # 1. Refuses if paper: false
            with open(cfg_p, "w") as fh:
                json.dump({"paper": False}, fh)
            code, _, err = run_mod(broker, [
                "execute-alpaca", "--orders", orders_p, "--risk", risk_p,
                "--state", state_p, "--config", cfg_p, "--env-file", env_p,
            ])
            self.assertEqual(code, 2)
            self.assertIn("paper mode", err)

            # 2. Refuses if risk verdict not PASS
            with open(cfg_p, "w") as fh:
                json.dump({"paper": True}, fh)
            fp = broker.fingerprint(order)
            with open(risk_p, "w") as fh:
                json.dump({"results": [{"fingerprint": fp, "verdict": "BLOCK"}]}, fh)
            code, _, err = run_mod(broker, [
                "execute-alpaca", "--orders", orders_p, "--risk", risk_p,
                "--state", state_p, "--config", cfg_p, "--env-file", env_p,
            ])
            self.assertEqual(code, 2)
            self.assertIn("did not PASS", err)

            # 3. Refuses if PASS but not APPROVED
            with open(risk_p, "w") as fh:
                json.dump({"results": [{"fingerprint": fp, "verdict": "PASS"}]}, fh)
            code, _, err = run_mod(broker, [
                "execute-alpaca", "--orders", orders_p, "--risk", risk_p,
                "--state", state_p, "--config", cfg_p, "--env-file", env_p,
            ])
            self.assertEqual(code, 2)
            self.assertIn("APPROVED", err)

            # 4. Approve then execute-alpaca with mocked alpaca_request
            code, _, err = run_mod(broker, [
                "approve", "--index", "0", "--reply", "yes buy 4 GE",
                "--orders", orders_p, "--risk", risk_p, "--state", state_p,
            ])
            self.assertEqual(code, 0, err)

            orig_req = broker.alpaca_request
            seen = []

            def fake_req(method, path, creds, payload=None, timeout=20):
                seen.append((method, path, payload))
                return {"id": "alpaca-ord-123", "status": "accepted"}

            broker.alpaca_request = fake_req
            try:
                code, out, err = run_mod(broker, [
                    "execute-alpaca", "--index", "0", "--orders", orders_p, "--risk", risk_p,
                    "--state", state_p, "--config", cfg_p, "--env-file", env_p, "--json",
                ])
                self.assertEqual(code, 0, err)
            finally:
                broker.alpaca_request = orig_req

            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], "POST")
            self.assertEqual(seen[0][1], "/v2/orders")
            res = json.loads(out)
            self.assertEqual(res["submitted"]["order_id"], "alpaca-ord-123")
            with open(state_p) as fh:
                st = json.load(fh)
            self.assertEqual(st["history"][-1]["order_id"], "alpaca-ord-123")

    def test_alpaca_sync_writes_live_cash_positions_and_bracket_levels(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_p = os.path.join(tmp, "config.json")
            pf_p = os.path.join(tmp, "portfolio.json")
            env_p = os.path.join(tmp, "alpaca.env")
            with open(cfg_p, "w") as fh:
                json.dump({"paper": True, "budget": 100000}, fh)
            with open(env_p, "w") as fh:
                fh.write("ALPACA_API_KEY=PKTESTKEY123456\nALPACA_SECRET_KEY=SECRETTEST123456\nALPACA_PAPER_TRADE=true\n")

            orig_req = broker.alpaca_request

            def fake_req(method, path, creds, payload=None, timeout=20):
                if path == "/v2/account":
                    return {"account_number": "PA3T28E6W", "cash": "98615.24", "equity": "100020.00"}
                if path == "/v2/positions":
                    return [{"symbol": "GE", "qty": "4", "avg_entry_price": "346.19", "current_price": "351.19"}]
                if path.startswith("/v2/orders"):
                    return [{
                        "symbol": "GE", "side": "buy", "type": "market",
                        "legs": [
                            {"symbol": "GE", "side": "sell", "type": "limit", "limit_price": "394.77"},
                            {"symbol": "GE", "side": "sell", "type": "stop", "stop_price": "321.90"},
                        ],
                    }]
                raise AssertionError("unexpected path: " + path)

            broker.alpaca_request = fake_req
            try:
                code, out, err = run_mod(broker, [
                    "alpaca-sync", "--config", cfg_p, "--portfolio", pf_p, "--env-file", env_p, "--json",
                ])
                self.assertEqual(code, 0, err)
            finally:
                broker.alpaca_request = orig_req

            pf = json.loads(out)
            self.assertEqual(pf["source"], "alpaca_paper")
            self.assertEqual(pf["account_number"], "PA3T28E6W")
            self.assertEqual(pf["cash"], 98615.24)
            self.assertEqual(pf["equity"], 100020.0)
            self.assertEqual(len(pf["positions"]), 1)
            pos = pf["positions"][0]
            self.assertEqual(pos["symbol"], "GE")
            self.assertEqual(pos["qty"], 4)
            self.assertEqual(pos["stop"], 321.9)
            self.assertEqual(pos["target"], 394.77)
            self.assertAlmostEqual(pos["max_loss"], 97.16, places=2)

    def test_protect_alpaca_submits_gtc_oco(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_p = os.path.join(tmp, "config.json")
            state_p = os.path.join(tmp, "state.json")
            env_p = os.path.join(tmp, "alpaca.env")
            with open(env_p, "w") as fh:
                fh.write("ALPACA_API_KEY=PKTESTKEY123456\nALPACA_SECRET_KEY=SECRETTEST123456\nALPACA_PAPER_TRADE=true\n")

            with open(cfg_p, "w") as fh:
                json.dump({"paper": False}, fh)
            code, _, err = run_mod(broker, [
                "protect-alpaca", "GE", "--qty", "4", "--stop", "321.90", "--target", "394.77",
                "--config", cfg_p, "--state", state_p, "--env-file", env_p,
            ])
            self.assertEqual(code, 2)
            self.assertIn("paper mode", err)

            with open(cfg_p, "w") as fh:
                json.dump({"paper": True}, fh)
            orig_req = broker.alpaca_request
            seen = []

            def fake_req(method, path, creds, payload=None, timeout=20):
                seen.append((method, path, payload))
                return {"id": "oco-999", "status": "accepted"}

            broker.alpaca_request = fake_req
            try:
                code, out, err = run_mod(broker, [
                    "protect-alpaca", "GE", "--qty", "4", "--stop", "321.90", "--target", "394.77",
                    "--config", cfg_p, "--state", state_p, "--env-file", env_p, "--json",
                ])
                self.assertEqual(code, 0, err)
            finally:
                broker.alpaca_request = orig_req

            self.assertEqual(len(seen), 1)
            self.assertEqual(seen[0][0], "POST")
            self.assertEqual(seen[0][1], "/v2/orders")
            self.assertEqual(seen[0][2], {
                "symbol": "GE", "side": "sell", "qty": "4", "type": "limit",
                "time_in_force": "gtc", "order_class": "oco",
                "take_profit": {"limit_price": "394.77"},
                "stop_loss": {"stop_price": "321.9"},
            })
            res = json.loads(out)
            self.assertEqual(res["protected"]["order_id"], "oco-999")


if __name__ == "__main__":
    unittest.main()
