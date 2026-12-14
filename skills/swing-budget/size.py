#!/usr/bin/env python3
"""Swing position sizer for swing-budget. Standard library only.

Reads trader/plan.json, trader/config.json, and optional trader/portfolio.json
and sizes whole shares inside 4 limits:
  1. max_loss_per_trade_usd
  2. max_position_pct
  3. max_order_usd
  4. available cash above cash_buffer_pct

Writes ONE GTC bracket order to trader/orders.json. Nothing is placed.

    python3 size.py --write
    python3 size.py --budget 10000 --max-loss 100 --write
"""

import argparse
import datetime
import json
import math
import os
import sys

DEFAULT_CONFIG = {
    "budget": 10000,
    "cash_buffer_pct": 10,
    "max_position_pct": 25,
    "max_order_usd": 2500,
    "min_order_usd": 50,
    "max_loss_per_trade_usd": 100,
    "max_portfolio_heat_pct": 6.0,
    "max_open_positions": 5,
    "max_orders_per_day": 5,
    "min_reward_risk": 2.0,
    "require_stop": True,
    "default_max_hold_days": 15,
    "earnings_buffer_days": 2,
    "allow_hold_through_earnings": False,
    "time_in_force": "gtc",
    "fractional": False,
    "broker": "paper_local",
    "paper": True,
    "blocked": [],
    "allow_options": False,
    "allow_margin": False,
    "allow_short": False,
}


class SizeError(Exception):
    pass


def read_json(path):
    if not path or not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def account_state(cfg, portfolio=None):
    budget = float(cfg.get("budget") or 10000.0)
    if not portfolio:
        return budget, budget, {}
    cash = float(portfolio.get("cash", budget))
    positions = portfolio.get("positions") or []
    held_val = 0.0
    by_sym = {}
    for p in positions:
        sym = str(p.get("symbol") or p.get("ticker") or "").upper()
        qty = float(p.get("qty") or 0.0)
        px = float(p.get("last_price") or p.get("entry") or 0.0)
        if sym and qty > 0:
            held_val += qty * px
            by_sym[sym] = by_sym.get(sym, 0.0) + qty * px
    equity = float(portfolio.get("equity")) if portfolio.get("equity") is not None else (cash + held_val)
    return cash, equity, by_sym


def size_plan(plan, cfg, portfolio=None):
    if not isinstance(plan, dict) or not plan.get("symbol"):
        raise SizeError("plan has no symbol (run swing-exit first)")
    sym = str(plan["symbol"]).upper()
    entry = float(plan.get("entry") or 0.0)
    stop = float(plan.get("stop") or 0.0)
    target = float(plan.get("target") or 0.0)
    if entry <= 0 or stop <= 0 or stop >= entry:
        raise SizeError("invalid long entry ($%s) / stop ($%s)" % (entry, stop))

    risk_ps = round(entry - stop, 4)
    max_loss = float(cfg.get("max_loss_per_trade_usd") or 100.0)
    if risk_ps > max_loss + 1e-9:
        raise SizeError(
            "REFUSED: 1 share of %s risks $%.2f ($%.2f - $%.2f), over your $%.2f max_loss_per_trade_usd. "
            "Tighten stop or pick a lower-priced/lower-ATR setup." % (sym, risk_ps, entry, stop, max_loss))

    cash, equity, held_by_sym = account_state(cfg, portfolio)
    buf_pct = float(cfg.get("cash_buffer_pct") or 0.0)
    investable_cash = max(0.0, cash - equity * (buf_pct / 100.0))
    pos_pct = float(cfg.get("max_position_pct") or 100.0)
    pos_room = max(0.0, equity * (pos_pct / 100.0) - held_by_sym.get(sym, 0.0))
    max_order = float(cfg.get("max_order_usd") or equity)
    min_order = float(cfg.get("min_order_usd") or 0.0)
    fractional = bool(cfg.get("fractional"))

    caps = [
        ("max_loss_per_trade_usd", max_loss / risk_ps),
        ("max_position_pct", pos_room / entry),
        ("max_order_usd", max_order / entry),
        ("cash_after_buffer", investable_cash / entry),
    ]
    if fractional:
        floored = [(name, round(val, 4)) for name, val in caps]
    else:
        floored = [(name, int(math.floor(val + 1e-9))) for name, val in caps]

    deciding_limit, shares = min(floored, key=lambda x: x[1])
    if shares <= 0:
        raise SizeError("REFUSED: 0 shares fit inside %s (cash $%.2f, equity $%.2f)" % (
            deciding_limit, cash, equity))

    order_usd = round(shares * entry, 2)
    if order_usd < min_order:
        raise SizeError("REFUSED: order value $%.2f is below min_order_usd $%.2f" % (order_usd, min_order))

    actual_max_loss = round(shares * risk_ps, 2)
    rr = round((target - entry) / risk_ps, 2) if target > entry else None
    tif = str(plan.get("time_in_force") or cfg.get("time_in_force") or "gtc").lower()

    order = {
        "symbol": sym,
        "side": "buy",
        "qty": shares,
        "type": "market",
        "time_in_force": tif,
        "order_class": "bracket",
        "stop_loss_stop_price": round(stop, 2),
        "take_profit_limit_price": round(target, 2),
        "plan": {
            "entry": round(entry, 2),
            "stop": round(stop, 2),
            "target": round(target, 2),
            "risk_per_share": round(risk_ps, 2),
            "reward_risk": rr,
            "max_loss_usd": actual_max_loss,
            "order_value_usd": order_usd,
            "deciding_limit": deciding_limit,
            "entry_date": plan.get("entry_date"),
            "max_hold_days": plan.get("max_hold_days"),
            "exit_by_date": plan.get("exit_by_date"),
            "earnings_date": plan.get("earnings_date"),
            "trail_rule": plan.get("trail_rule", "none"),
            "setup": plan.get("setup"),
        },
    }
    return order, {
        "cash": round(cash, 2),
        "equity": round(equity, 2),
        "investable_cash": round(investable_cash, 2),
        "limits": dict(floored),
        "deciding_limit": deciding_limit,
        "order_value_usd": order_usd,
        "max_loss_usd": actual_max_loss,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--plan", default="trader/plan.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--budget", type=float)
    ap.add_argument("--max-loss", type=float)
    ap.add_argument("--write", action="store_true", help="write trader/orders.json")
    ap.add_argument("--out", default="trader/orders.json")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    try:
        plan = read_json(a.plan)
        if not plan:
            raise SizeError("no plan at %s (run swing-exit first)" % a.plan)
        cfg = dict(DEFAULT_CONFIG)
        cfg.update(read_json(a.config) or {})
        if a.budget is not None:
            cfg["budget"] = a.budget
        if a.max_loss is not None:
            cfg["max_loss_per_trade_usd"] = a.max_loss
        portfolio = read_json(a.portfolio)
        order, summary = size_plan(plan, cfg, portfolio)
        doc = {
            "created_by": "swing-budget",
            "created_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "orders": [order],
        }
        if a.write:
            write_json(a.out, doc)
        if a.json:
            print(json.dumps({"orders": [order], "summary": summary}, indent=2))
        else:
            p = order["plan"]
            print("Swing position sizing for %s (account equity $%.2f, cash $%.2f):" % (
                order["symbol"], summary["equity"], summary["cash"]))
            print("  Shares:         %s ($%.2f @ $%.2f)" % (order["qty"], summary["order_value_usd"], p["entry"]))
            print("  Bracket (GTC):  stop-loss $%.2f, take-profit $%.2f (%.2fR)" % (
                order["stop_loss_stop_price"], order["take_profit_limit_price"], p["reward_risk"] or 0.0))
            print("  Max loss at stop: $%.2f (decided by %s)" % (
                summary["max_loss_usd"], summary["deciding_limit"]))
            if p.get("exit_by_date"):
                print("  Exit by:        %s (%s trading days)" % (p["exit_by_date"], p.get("max_hold_days")))
            if a.write:
                print("Wrote %s. Next: run swing-risk." % a.out)
        return 0
    except SizeError as e:
        print("budget: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
