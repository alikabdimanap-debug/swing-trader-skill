#!/usr/bin/env python3
"""Swing risk manager for swing-risk. Standard library only.

Validates every order in trader/orders.json against swing-trading risk rules:
  - Stop-loss required below entry, target above entry, min_reward_risk (2.0R)
  - max_loss_per_trade_usd (measured from higher of plan entry and fresh price)
  - max_position_pct (25%), max_order_usd, min_order_usd, cash_buffer_pct
  - Swing gates:
      1. max_open_positions (default 5)
      2. max_portfolio_heat_pct (default 6.0% across all open positions + new order)
      3. earnings_buffer_days (default 2: blocks if earnings falls before exit_by_date
         or within buffer days, unless allow_hold_through_earnings is true)
  - No short sales, margin, options, crypto, blocked tickers, or duplicates.

Prints PASS or BLOCK per order and records verdicts in trader/risk.json.

    python3 check.py
    python3 check.py --now "2026-10-19 10:15"
"""

import argparse
import datetime
import hashlib
import json
import os
import re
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

NYSE_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
CENT = 0.01 + 1e-9
CRYPTO_RE = re.compile(r"[-/](USD|USDT|USDC|BTC|ETH)$")
OPTION_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")


class RiskError(Exception):
    pass


def _nth_sunday(year, month, n):
    d = datetime.date(year, month, 1)
    d += datetime.timedelta(days=(6 - d.weekday()) % 7)
    return d + datetime.timedelta(weeks=n - 1)


def eastern_offset(utc):
    y = utc.year
    start = datetime.datetime.combine(_nth_sunday(y, 3, 2), datetime.time(7, 0))
    end = datetime.datetime.combine(_nth_sunday(y, 11, 1), datetime.time(6, 0))
    naive = utc.replace(tzinfo=None)
    return -4 if start <= naive < end else -5


def to_eastern(utc):
    return utc.replace(tzinfo=None) + datetime.timedelta(hours=eastern_offset(utc))


def eastern_to_utc(local):
    for off in (-4, -5):
        utc = local - datetime.timedelta(hours=off)
        if eastern_offset(utc) == off:
            return utc
    return local + datetime.timedelta(hours=5)


def parse_now(text):
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise RiskError('--now wants a time like "2026-10-19 10:15" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d):
    return d.weekday() < 5 and d.isoformat() not in NYSE_HOLIDAYS


def trading_days_between(start_d, end_d):
    if end_d <= start_d:
        return 0
    d = start_d
    cnt = 0
    while d < end_d:
        d += datetime.timedelta(days=1)
        if trading_day(d):
            cnt += 1
    return cnt


def _norm_num(v):
    if v is None or v == "":
        return ""
    f = float(v)
    return str(int(f)) if f == int(f) else ("%.4f" % f).rstrip("0").rstrip(".")


def fingerprint(order):
    """Deterministic SHA1[:16] fingerprint identical between swing-risk and swing-broker."""
    parts = [
        str(order.get("symbol") or "").upper(),
        str(order.get("side") or "").lower(),
        _norm_num(order.get("qty")),
        _norm_num(order.get("notional")),
        str(order.get("type") or "market").lower(),
        str(order.get("time_in_force") or "gtc").lower(),
        str(order.get("order_class") or "").lower(),
        _norm_num(order.get("stop_loss_stop_price")),
        _norm_num(order.get("take_profit_limit_price")),
    ]
    return hashlib.sha1("|".join(parts).encode("utf-8")).hexdigest()[:16]


def _f(x):
    if x is None or x == "":
        return None
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def money(x):
    return "${:,.2f}".format(x)


def read_json(path, required=False):
    if not path or not os.path.isfile(path):
        if required:
            raise RiskError("file not found: %s" % path)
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


def account_snapshot(cfg, portfolio, prices):
    budget = float(cfg.get("budget") or 10000.0)
    if not portfolio:
        return budget, budget, {}, 0.0, []
    cash = float(portfolio.get("cash", budget))
    positions = portfolio.get("positions") or []
    by_sym = {}
    held_val = 0.0
    open_heat = 0.0
    warns = []
    for p in positions:
        sym = str(p.get("symbol") or p.get("ticker") or "").upper()
        qty = _f(p.get("qty")) or 0.0
        if not sym or qty <= 0:
            continue
        entry = _f(p.get("entry")) or _f(p.get("avg_entry_price")) or 0.0
        px = _f((prices or {}).get(sym)) or _f(p.get("last_price")) or entry
        val = qty * px
        held_val += val
        by_sym[sym] = {"qty": by_sym.get(sym, {}).get("qty", 0.0) + qty,
                       "value": by_sym.get(sym, {}).get("value", 0.0) + val}
        stop = _f(p.get("stop"))
        if stop is not None and entry > stop:
            open_heat += qty * (entry - stop)
        elif stop is None:
            warns.append("existing position %s has no recorded stop in portfolio.json (heat unmeasured)" % sym)
    equity = float(portfolio.get("equity")) if portfolio.get("equity") is not None else (cash + held_val)
    return cash, equity, by_sym, round(open_heat, 2), warns


def placed_today(state, today_str):
    count = 0
    fps = set()
    for rec in (state or {}).get("history", []):
        if rec.get("action") in ("executed", "submitted", "approved") and str(rec.get("at", ""))[:10] == today_str:
            if rec.get("action") in ("executed", "submitted"):
                count += 1
                if rec.get("fingerprint"):
                    fps.add(rec["fingerprint"])
    return count, fps


def check_orders(orders, cfg, portfolio=None, prices=None, state=None, today_date=None):
    c = dict(DEFAULT_CONFIG)
    c.update(cfg or {})
    if today_date is None:
        today_date = datetime.date.today()
    today_str = today_date.isoformat()

    cash, equity, held_by_sym, existing_heat, acc_warns = account_snapshot(c, portfolio, prices)
    orders_today, placed_fps = placed_today(state, today_str)
    blocked_set = {str(s).upper() for s in (c.get("blocked") or [])}

    open_syms = set(held_by_sym.keys())
    batch_new_syms = set()
    batch_heat = 0.0
    batch_cash_used = 0.0
    batch_fps = set()
    batch_orders = 0

    results = []
    for idx, o in enumerate(orders):
        fp = fingerprint(o)
        sym = str(o.get("symbol") or "").upper()
        side = str(o.get("side") or "").lower()
        q = _f(o.get("qty"))
        notional = _f(o.get("notional"))
        otype = str(o.get("type") or "market").lower()
        tif = str(o.get("time_in_force") or "gtc").lower()
        oclass = str(o.get("order_class") or "").lower()
        plan = o.get("plan") if isinstance(o.get("plan"), dict) else {}

        reasons = []
        warns = list(acc_warns) if idx == 0 else []

        if not sym:
            reasons.append("symbol is missing")
        if sym in blocked_set:
            reasons.append("blocked: %s is in config.blocked" % sym)
        if not c.get("allow_options") and OPTION_RE.match(sym):
            reasons.append("options are disabled (allow_options: false)")
        if CRYPTO_RE.search(sym):
            reasons.append("crypto symbols are disabled (US stocks only)")
        if side not in ("buy", "sell"):
            reasons.append("side must be 'buy' or 'sell'")
        if otype not in ("market", "limit", "stop", "stop_limit"):
            reasons.append("unsupported order type %r" % otype)
        if (q is None or q <= 0) and (notional is None or notional <= 0):
            reasons.append("qty or notional must be > 0")
        if fp in placed_fps or fp in batch_fps:
            reasons.append("duplicate order (fingerprint %s already placed or in batch)" % fp)

        max_orders_day = int(c.get("max_orders_per_day") or 0)
        if max_orders_day and (orders_today + batch_orders + 1) > max_orders_day:
            reasons.append("daily order limit: %d orders already today (max_orders_per_day %d)" % (
                orders_today + batch_orders, max_orders_day))

        held_qty = held_by_sym.get(sym, {}).get("qty", 0.0)
        held_val = held_by_sym.get(sym, {}).get("value", 0.0)
        is_exit = (side == "sell" and held_qty > 0 and (q is None or q <= held_qty + 1e-9))

        if side == "sell" and not is_exit and not c.get("allow_short"):
            reasons.append("short: selling %s with only %s shares held (allow_short: false)" % (sym, held_qty))

        plan_entry = _f(plan.get("entry")) or _f(o.get("limit_price"))
        fresh_px = _f((prices or {}).get(sym))
        ref = max(plan_entry, fresh_px) if (plan_entry and fresh_px) else (fresh_px or plan_entry)
        order_val = notional if notional is not None else ((q * ref) if (q and ref) else None)

        stop = _f(o.get("stop_loss_stop_price")) or _f(plan.get("stop"))
        target = _f(o.get("take_profit_limit_price")) or _f(plan.get("target"))
        max_loss = None
        rr = None

        if side == "buy":
            if not ref or ref <= 0:
                reasons.append("no reference entry price for %s" % sym)
            if oclass and oclass != "bracket":
                reasons.append("unexpected order_class %r for swing entry" % oclass)
            if order_val is not None:
                min_ord = _f(c.get("min_order_usd"))
                max_ord = _f(c.get("max_order_usd"))
                if min_ord and order_val < min_ord - CENT:
                    reasons.append("order size %s is below min_order_usd %s" % (money(order_val), money(min_ord)))
                if max_ord and order_val > max_ord + CENT:
                    reasons.append("order size %s exceeds max_order_usd %s" % (money(order_val), money(max_ord)))

                rem_cash = cash - batch_cash_used
                after_cash = rem_cash - order_val
                buf_usd = equity * float(c.get("cash_buffer_pct") or 0.0) / 100.0
                if after_cash < -CENT and not c.get("allow_margin"):
                    reasons.append("cash: order %s exceeds remaining cash %s (margin off)" % (
                        money(order_val), money(max(rem_cash, 0.0))))
                elif after_cash < buf_usd - CENT:
                    reasons.append("cash buffer: leaves %s cash, below %s%% buffer (%s)" % (
                        money(max(after_cash, 0.0)), c.get("cash_buffer_pct"), money(buf_usd)))

                pos_limit = equity * float(c.get("max_position_pct") or 100.0) / 100.0
                if equity > 0 and (held_val + order_val) > pos_limit + CENT:
                    reasons.append("position cap: %s total %s exceeds %s%% of %s (%s)" % (
                        sym, money(held_val + order_val), c.get("max_position_pct"),
                        money(equity), money(pos_limit)))

            if not stop:
                if c.get("require_stop", True):
                    reasons.append("stop: every swing entry requires a stop-loss (require_stop: true)")
            elif ref:
                if stop >= ref - CENT:
                    reasons.append("stop $%.2f must be below entry $%.2f for a long" % (stop, ref))
                else:
                    risk_ps = round(ref - stop, 4)
                    shares = q if q is not None else (order_val / ref)
                    max_loss = round(shares * risk_ps, 2)
                    cap = _f(c.get("max_loss_per_trade_usd"))
                    if cap and max_loss > cap + CENT:
                        reasons.append("max loss: %s exceeds max_loss_per_trade_usd %s" % (
                            money(max_loss), money(cap)))

                    min_rr = _f(c.get("min_reward_risk"))
                    if target:
                        if target <= ref + CENT:
                            reasons.append("target $%.2f must be above entry $%.2f" % (target, ref))
                        else:
                            rr = round((target - ref) / risk_ps, 2)
                            if min_rr and rr < min_rr - 1e-9:
                                reasons.append("reward:risk %.2fR is below min_reward_risk %.2fR" % (rr, min_rr))
                    elif min_rr:
                        reasons.append("no target set to verify min_reward_risk %.2fR" % min_rr)

            # Swing gate 1: max_open_positions
            max_pos = int(c.get("max_open_positions") or 0)
            projected_syms = open_syms | batch_new_syms | {sym}
            if max_pos and sym not in (open_syms | batch_new_syms) and len(projected_syms) > max_pos:
                reasons.append("max_open_positions: opening %s would make %d positions (limit %d)" % (
                    sym, len(projected_syms), max_pos))

            # Swing gate 2: max_portfolio_heat_pct
            max_heat_pct = _f(c.get("max_portfolio_heat_pct"))
            if max_heat_pct and max_loss is not None and equity > 0:
                projected_heat = existing_heat + batch_heat + max_loss
                heat_limit = equity * (max_heat_pct / 100.0)
                if projected_heat > heat_limit + CENT:
                    reasons.append(
                        "portfolio heat: open %s + batch %s + new %s = %s (%.2f%%), over %.1f%% limit (%s)" % (
                            money(existing_heat), money(batch_heat), money(max_loss),
                            money(projected_heat), 100.0 * projected_heat / equity,
                            max_heat_pct, money(heat_limit)))

            # Swing gate 3: earnings_buffer_days
            earn_s = plan.get("earnings_date")
            if earn_s and not c.get("allow_hold_through_earnings", False):
                try:
                    earn_d = datetime.date.fromisoformat(str(earn_s))
                    exit_by_s = plan.get("exit_by_date")
                    exit_by_d = datetime.date.fromisoformat(str(exit_by_s)) if exit_by_s else None
                    buf_days = int(c.get("earnings_buffer_days") or 2)
                    td_to_earn = trading_days_between(today_date, earn_d) if earn_d >= today_date else -1
                    if earn_d < today_date:
                        pass
                    elif exit_by_d and earn_d <= exit_by_d:
                        reasons.append("earnings guard: %s earnings %s falls on/before exit_by_date %s" % (
                            sym, earn_s, exit_by_s))
                    elif 0 <= td_to_earn <= buf_days:
                        reasons.append("earnings guard: %s earnings %s is within %d trading day(s) (buffer %d)" % (
                            sym, earn_s, td_to_earn, buf_days))
                except ValueError:
                    warns.append("unrecognized earnings_date %r in plan" % earn_s)

            if tif != "gtc":
                warns.append("swing entry uses time_in_force=%r (expected 'gtc')" % tif)

        verdict = "PASS" if not reasons else "BLOCK"
        if verdict == "PASS":
            batch_fps.add(fp)
            batch_orders += 1
            if side == "buy":
                batch_new_syms.add(sym)
                if max_loss is not None:
                    batch_heat += max_loss
                if order_val is not None:
                    batch_cash_used += order_val

        results.append({
            "index": idx,
            "symbol": sym,
            "side": side,
            "qty": q,
            "fingerprint": fp,
            "verdict": verdict,
            "reasons": reasons,
            "warnings": warns,
            "metrics": {
                "ref_price": round(ref, 2) if ref else None,
                "order_value_usd": round(order_val, 2) if order_val is not None else None,
                "max_loss_usd": max_loss,
                "reward_risk": rr,
                "existing_heat_usd": existing_heat,
                "projected_heat_usd": round(existing_heat + batch_heat, 2),
                "projected_heat_pct": round(100.0 * (existing_heat + batch_heat) / equity, 2) if equity > 0 else 0.0,
            },
        })

    return {
        "checked_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "today": today_str,
        "account": {
            "cash": round(cash, 2),
            "equity": round(equity, 2),
            "open_positions": len(open_syms),
            "existing_heat_usd": existing_heat,
            "existing_heat_pct": round(100.0 * existing_heat / equity, 2) if equity > 0 else 0.0,
        },
        "results": results,
    }


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--orders", default="trader/orders.json")
    ap.add_argument("--config", default="trader/config.json")
    ap.add_argument("--portfolio", default="trader/portfolio.json")
    ap.add_argument("--prices", default="trader/prices.json")
    ap.add_argument("--state", default="trader/broker_state.json")
    ap.add_argument("--out", default="trader/risk.json")
    ap.add_argument("--now")
    ap.add_argument("--no-write", action="store_true")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)

    try:
        now = parse_now(a.now)
        today_d = to_eastern(now).date()
        odoc = read_json(a.orders, required=True)
        orders = odoc.get("orders") if isinstance(odoc, dict) else odoc
        if not orders:
            raise RiskError("no orders in %s" % a.orders)
        cfg = read_json(a.config) or {}
        portfolio = read_json(a.portfolio)
        pdoc = read_json(a.prices) or {}
        prices = pdoc.get("prices", pdoc) if isinstance(pdoc, dict) else {}
        state = read_json(a.state)

        res = check_orders(orders, cfg, portfolio=portfolio, prices=prices, state=state, today_date=today_d)
        if not a.no_write:
            write_json(a.out, res)
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            acc = res["account"]
            print("Swing risk check (%s, equity $%.2f, open %d pos, heat $%.2f / %.2f%%):" % (
                res["today"], acc["equity"], acc["open_positions"],
                acc["existing_heat_usd"], acc["existing_heat_pct"]))
            for r in res["results"]:
                m = r["metrics"]
                print("  [%s] #%d %s %s %s (fp %s)  max_loss=$%s  R:R=%s  heat=%.2f%%" % (
                    r["verdict"], r["index"], r["side"].upper(), r["qty"], r["symbol"], r["fingerprint"],
                    m["max_loss_usd"] if m["max_loss_usd"] is not None else "-",
                    m["reward_risk"] if m["reward_risk"] is not None else "-",
                    m["projected_heat_pct"]))
                for reason in r["reasons"]:
                    print("      BLOCK: " + reason)
                for w in r["warnings"]:
                    print("      WARN: " + w)
            if not a.no_write:
                print("Wrote %s. Next: review ticket in swing-broker." % a.out)
        return 0 if all(r["verdict"] == "PASS" for r in res["results"]) else 1
    except RiskError as e:
        print("risk: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
