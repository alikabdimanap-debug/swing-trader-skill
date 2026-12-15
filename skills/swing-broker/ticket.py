#!/usr/bin/env python3
"""Swing paper broker & local portfolio simulator for swing-broker. Standard library only.

Strictly paper-first (paper: true by default). Never executes or emits an
approved order without BOTH:
  1. PASS verdict in trader/risk.json (matching deterministic fingerprint)
  2. Explicit user confirmation (`approve --reply "yes ..."`)

Supports two paper modes:
  - paper_local (default): local virtual $10,000 portfolio in trader/portfolio.json
    and closed-trade journal in trader/trade_journal.json.
  - alpaca: builds exact GTC bracket JSON for Alpaca Paper MCP (which pairs
    natively with TradingView's Trading Panel).

    python3 ticket.py show
    python3 ticket.py approve --index 0 --reply "yes buy 13 NVDA"
    python3 ticket.py execute-local --index 0
    python3 ticket.py status --prices trader/prices.json
    python3 ticket.py close NVDA --price 157.50 --reason target
"""

import argparse
import datetime
import hashlib
import json
import os
import re
import ssl
import sys
import urllib.error
import urllib.request

DEFAULT_BUDGET = 10000.0
ALPACA_PAPER_BASE = "https://paper-api.alpaca.markets"


class BrokerError(Exception):
    pass


def _norm_num(v):
    if v is None or v == "":
        return ""
    f = float(v)
    return str(int(f)) if f == int(f) else ("%.4f" % f).rstrip("0").rstrip(".")


def fingerprint(order):
    """Exact same deterministic SHA1[:16] fingerprint as swing-risk/check.py."""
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


def read_json(path, required=False):
    if not path or not os.path.isfile(path):
        if required:
            raise BrokerError("file not found: %s" % path)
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


def now_utc_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def today_iso(now_arg=None):
    if now_arg:
        return str(now_arg)[:10]
    return datetime.date.today().isoformat()


def tool_input(order):
    """Build exact Alpaca place_stock_order MCP input payload."""
    out = {
        "symbol": str(order["symbol"]).upper(),
        "side": str(order["side"]).lower(),
        "type": str(order.get("type") or "market").lower(),
        "time_in_force": str(order.get("time_in_force") or "gtc").lower(),
    }
    if order.get("qty") is not None:
        out["quantity"] = order["qty"]
    if order.get("notional") is not None:
        out["notional"] = order["notional"]
    if order.get("limit_price") is not None:
        out["limit_price"] = order["limit_price"]
    if order.get("order_class"):
        out["order_class"] = order["order_class"]
    if order.get("stop_loss_stop_price") is not None:
        out["stop_loss_stop_price"] = order["stop_loss_stop_price"]
    if order.get("take_profit_limit_price") is not None:
        out["take_profit_limit_price"] = order["take_profit_limit_price"]
    return out


def _ssl_context():
    ca = ssl.get_default_verify_paths().cafile
    if not ca and os.path.isfile("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def load_alpaca_env(env_path="trader/alpaca.env"):
    """Load Alpaca Paper API keys from env_path or OS environment. Strictly paper-only."""
    env = {}
    if env_path and os.path.isfile(env_path):
        with open(env_path, encoding="utf-8") as fh:
            for raw in fh:
                line = raw.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip("\"'")
    key = (env.get("ALPACA_API_KEY") or os.environ.get("ALPACA_API_KEY") or "").strip()
    secret = (env.get("ALPACA_SECRET_KEY") or os.environ.get("ALPACA_SECRET_KEY") or "").strip()
    paper = (env.get("ALPACA_PAPER_TRADE") or os.environ.get("ALPACA_PAPER_TRADE") or "true").strip().lower()
    if paper not in ("true", "1", "yes"):
        raise BrokerError("ALPACA_PAPER_TRADE must be 'true' (live trading is disabled)")
    if not key or not secret or "PASTE_YOUR" in key or "PASTE_YOUR" in secret:
        raise BrokerError("Alpaca Paper API keys not configured in %s" % env_path)
    return {"api_key": key, "secret_key": secret, "paper": True}


def alpaca_request(method, path, creds, payload=None, timeout=20):
    url = ALPACA_PAPER_BASE + path
    headers = {
        "APCA-API-KEY-ID": creds["api_key"],
        "APCA-API-SECRET-KEY": creds["secret_key"],
        "Accept": "application/json",
    }
    data = None
    if payload is not None:
        headers["Content-Type"] = "application/json"
        data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as resp:
            body = resp.read().decode("utf-8", "replace")
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", "replace") if exc.fp else ""
        raise BrokerError("Alpaca Paper HTTP %d on %s %s: %s" % (exc.code, method, path, body[:300]))
    except urllib.error.URLError as exc:
        raise BrokerError("Could not reach Alpaca Paper API: %s" % exc.reason)


def alpaca_order_payload(order):
    """Build exact Alpaca REST v2 POST /v2/orders JSON payload."""
    otype = str(order.get("type") or "market").lower()
    tif = str(order.get("time_in_force") or "gtc").lower()
    stop = order.get("stop_loss_stop_price")
    target = order.get("take_profit_limit_price")
    oclass = order.get("order_class")
    if (stop is not None or target is not None) and not oclass:
        oclass = "bracket"
    limit_px = order.get("limit_price")
    # Alpaca expires child bracket legs at EOD if the parent uses time_in_force=day.
    # Use a marketable GTC limit order when a reference entry price is known so legs stay GTC.
    if otype == "market" and tif == "gtc":
        if oclass == "bracket":
            ref_entry = limit_px or (order.get("plan") or {}).get("entry")
            if ref_entry is not None and float(ref_entry) > 0:
                otype = "limit"
                limit_px = round(float(ref_entry) * 1.005, 2)
            else:
                tif = "day"
        else:
            tif = "day"
    body = {
        "symbol": str(order["symbol"]).upper(),
        "side": str(order["side"]).lower(),
        "type": otype,
        "time_in_force": tif,
    }
    if order.get("qty") is not None:
        body["qty"] = _norm_num(order["qty"])
    if order.get("notional") is not None:
        body["notional"] = _norm_num(order["notional"])
    if limit_px is not None:
        body["limit_price"] = _norm_num(limit_px)
    if oclass:
        body["order_class"] = oclass
    if target is not None:
        body["take_profit"] = {"limit_price": _norm_num(target)}
    if stop is not None:
        body["stop_loss"] = {"stop_price": _norm_num(stop)}
    return body


def risk_verdict(risk_doc, fp):
    if not risk_doc:
        return None
    for r in risk_doc.get("results") or []:
        if r.get("fingerprint") == fp:
            return r
    return None


def latest_action(state_doc, fp):
    if not state_doc:
        return None
    matches = [h for h in (state_doc.get("history") or []) if h.get("fingerprint") == fp]
    return matches[-1] if matches else None


def status_of(order, risk_doc, state_doc):
    fp = fingerprint(order)
    rv = risk_verdict(risk_doc, fp)
    act = latest_action(state_doc, fp)
    if rv is None:
        return "UNCHECKED", rv, act
    if rv.get("verdict") != "PASS":
        return "BLOCKED", rv, act
    if act and act.get("action") in ("executed", "submitted"):
        return "EXECUTED", rv, act
    if act and act.get("action") == "declined":
        return "DECLINED", rv, act
    if act and act.get("action") == "approved":
        return "APPROVED", rv, act
    return "READY", rv, act


def parse_yes(reply, order):
    text = (reply or "").strip()
    lo = text.lower()
    if not re.match(r"^(yes|y|да)\b", lo):
        raise BrokerError("confirmation must start with 'yes' (got %r)" % reply)
    sym = str(order.get("symbol") or "").upper()
    tokens = re.findall(r"\b[A-Z]{1,5}\b", text.upper())
    other_syms = [t for t in tokens if t not in ("YES", "Y", "BUY", "SELL", "GTC", "USD", "OK", sym)]
    if other_syms:
        raise BrokerError("confirmation mentions %s instead of %s" % (", ".join(other_syms), sym))
    nums = [float(x) for x in re.findall(r"\b\d+(?:\.\d+)?\b", text)]
    qty = order.get("qty")
    if nums and qty is not None:
        allowed = {float(qty)}
        for k in ("stop_loss_stop_price", "take_profit_limit_price"):
            if order.get(k) is not None:
                allowed.add(float(order[k]))
        plan = order.get("plan") or {}
        if plan.get("entry") is not None:
            allowed.add(float(plan["entry"]))
        if not any(abs(n - a) < 1e-6 for n in nums for a in allowed):
            raise BrokerError("number(s) %s in reply do not match order qty %s or prices" % (nums, qty))
    return True


def init_portfolio(cfg):
    budget = float((cfg or {}).get("budget") or DEFAULT_BUDGET)
    return {
        "cash": round(budget, 2),
        "equity": round(budget, 2),
        "starting_budget": round(budget, 2),
        "positions": [],
        "updated_at": now_utc_iso(),
    }


def recompute_equity(pf):
    cash = float(pf.get("cash") or 0.0)
    pos_val = 0.0
    for p in pf.get("positions") or []:
        qty = float(p.get("qty") or 0.0)
        px = float(p.get("last_price") or p.get("entry") or 0.0)
        pos_val += qty * px
    pf["cash"] = round(cash, 2)
    pf["equity"] = round(cash + pos_val, 2)
    pf["updated_at"] = now_utc_iso()


def append_state(state_path, rec):
    state = read_json(state_path) or {"history": []}
    state.setdefault("history", []).append(rec)
    write_json(state_path, state)


def _pick_order(odoc, index):
    orders = odoc.get("orders") if isinstance(odoc, dict) else odoc
    if not orders:
        raise BrokerError("no orders in orders.json")
    if index < 0 or index >= len(orders):
        raise BrokerError("order index %d out of range (0..%d)" % (index, len(orders) - 1))
    return orders[index]


def cmd_show(a):
    odoc = read_json(a.orders, required=True)
    orders = odoc.get("orders") if isinstance(odoc, dict) else odoc
    cfg = read_json(a.config) or {}
    risk_doc = read_json(a.risk)
    state_doc = read_json(a.state)
    broker = cfg.get("broker", "paper_local")
    paper = cfg.get("paper", True)

    out = []
    for i, o in enumerate(orders):
        fp = fingerprint(o)
        st, rv, _ = status_of(o, risk_doc, state_doc)
        plan = o.get("plan") or {}
        payload = tool_input(o) if st in ("READY", "APPROVED") else None
        out.append({
            "index": i,
            "fingerprint": fp,
            "status": st,
            "broker": broker,
            "paper": paper,
            "order": o,
            "alpaca_tool_input": payload,
            "risk_reasons": (rv or {}).get("reasons", []),
        })
        if not a.json:
            print("=== Ticket #%d [%s] (fp %s | broker=%s | paper=%s) ===" % (
                i, st, fp, broker, paper))
            print("  %s %s %s (%s, %s)" % (
                str(o.get("side", "")).upper(), o.get("qty"), o.get("symbol"),
                o.get("type", "market"), o.get("time_in_force", "gtc").upper()))
            if o.get("stop_loss_stop_price") or o.get("take_profit_limit_price"):
                print("  Bracket: stop $%s | target $%s | max_loss $%s | R:R %s" % (
                    o.get("stop_loss_stop_price"), o.get("take_profit_limit_price"),
                    plan.get("max_loss_usd", "-"), plan.get("reward_risk", "-")))
            if plan.get("exit_by_date"):
                print("  Time-stop: exit by %s (%s trading days)" % (
                    plan["exit_by_date"], plan.get("max_hold_days", "-")))
            if rv and rv.get("reasons"):
                for r in rv["reasons"]:
                    print("  BLOCKED: " + r)
            if st == "READY":
                print("  To approve: confirm with 'yes' -> approve --index %d --reply \"yes ...\"" % i)
            if payload and broker == "alpaca":
                print("  Alpaca MCP payload: " + json.dumps(payload))
    if a.json:
        print(json.dumps({"tickets": out}, indent=2))
    return 0


def cmd_approve(a):
    odoc = read_json(a.orders, required=True)
    order = _pick_order(odoc, a.index)
    risk_doc = read_json(a.risk, required=True)
    state_doc = read_json(a.state)
    st, rv, _ = status_of(order, risk_doc, state_doc)
    if st == "BLOCKED" or rv is None or rv.get("verdict") != "PASS":
        raise BrokerError("cannot approve order #%d: risk verdict is not PASS (run swing-risk)" % a.index)
    parse_yes(a.reply, order)
    fp = fingerprint(order)
    rec = {
        "at": now_utc_iso(),
        "action": "approved",
        "fingerprint": fp,
        "symbol": order["symbol"],
        "side": order["side"],
        "qty": order.get("qty"),
        "reply": a.reply.strip(),
    }
    append_state(a.state, rec)
    if a.json:
        print(json.dumps(rec, indent=2))
    else:
        print("APPROVED #%d %s %s %s (fp %s)." % (a.index, order["side"].upper(), order.get("qty"), order["symbol"], fp))
    return 0


def cmd_decline(a):
    odoc = read_json(a.orders, required=True)
    order = _pick_order(odoc, a.index)
    fp = fingerprint(order)
    rec = {
        "at": now_utc_iso(),
        "action": "declined",
        "fingerprint": fp,
        "symbol": order["symbol"],
        "reason": a.reason or "declined by user",
    }
    append_state(a.state, rec)
    print("DECLINED #%d %s (fp %s)." % (a.index, order["symbol"], fp))
    return 0


def cmd_execute_local(a):
    cfg = read_json(a.config) or {}
    if not cfg.get("paper", True):
        raise BrokerError("execute-local only runs in paper mode (paper: true)")
    odoc = read_json(a.orders, required=True)
    order = _pick_order(odoc, a.index)
    risk_doc = read_json(a.risk, required=True)
    state_doc = read_json(a.state)
    st, rv, _ = status_of(order, risk_doc, state_doc)
    if rv is None or rv.get("verdict") != "PASS":
        raise BrokerError("order #%d did not PASS swing-risk" % a.index)
    if st != "APPROVED":
        raise BrokerError("order #%d status is %s (must be APPROVED via approve --reply 'yes ...')" % (a.index, st))

    sym = str(order["symbol"]).upper()
    side = str(order["side"]).lower()
    qty = float(order["qty"])
    plan = order.get("plan") or {}
    fill_px = float(a.price if a.price is not None else (plan.get("entry") or 0.0))
    if fill_px <= 0:
        raise BrokerError("no fill price (pass --price X)")

    pf = read_json(a.portfolio) or init_portfolio(cfg)
    pf.setdefault("positions", [])
    date_s = today_iso(a.now)

    if side == "buy":
        cost = round(qty * fill_px, 2)
        if cost > float(pf["cash"]) + 1e-6 and not cfg.get("allow_margin", False):
            raise BrokerError("insufficient cash $%.2f for cost $%.2f" % (pf["cash"], cost))
        pf["cash"] = round(float(pf["cash"]) - cost, 2)
        stop = order.get("stop_loss_stop_price") or plan.get("stop")
        target = order.get("take_profit_limit_price") or plan.get("target")
        max_loss = round(qty * max(0.0, fill_px - float(stop)), 2) if stop else None
        existing = next((p for p in pf["positions"] if str(p.get("symbol")).upper() == sym), None)
        if existing:
            old_q = float(existing["qty"])
            new_q = old_q + qty
            existing["entry"] = round((old_q * float(existing["entry"]) + qty * fill_px) / new_q, 2)
            existing["qty"] = int(new_q) if new_q == int(new_q) else new_q
            existing["last_price"] = round(fill_px, 2)
            if stop:
                existing["stop"] = float(stop)
            if target:
                existing["target"] = float(target)
            if existing.get("stop"):
                existing["max_loss"] = round(float(existing["qty"]) * max(0.0, float(existing["entry"]) - float(existing["stop"])), 2)
        else:
            pf["positions"].append({
                "symbol": sym,
                "qty": int(qty) if qty == int(qty) else qty,
                "entry": round(fill_px, 2),
                "last_price": round(fill_px, 2),
                "stop": float(stop) if stop is not None else None,
                "target": float(target) if target is not None else None,
                "max_loss": max_loss,
                "entry_date": plan.get("entry_date") or date_s,
                "max_hold_days": plan.get("max_hold_days"),
                "exit_by_date": plan.get("exit_by_date"),
                "earnings_date": plan.get("earnings_date"),
                "trail_rule": plan.get("trail_rule", "none"),
            })
    else:
        pos = next((p for p in pf["positions"] if str(p.get("symbol")).upper() == sym), None)
        if not pos or float(pos["qty"]) < qty - 1e-9:
            raise BrokerError("cannot sell %s shares of %s (not held)" % (qty, sym))
        _apply_close(pf, a.journal, sym, qty, fill_px, reason="ticket_sell", date_s=date_s)

    recompute_equity(pf)
    write_json(a.portfolio, pf)

    fp = fingerprint(order)
    rec = {
        "at": now_utc_iso(),
        "action": "executed",
        "mode": "paper_local",
        "fingerprint": fp,
        "symbol": sym,
        "side": side,
        "qty": qty,
        "price": round(fill_px, 2),
    }
    append_state(a.state, rec)
    if a.json:
        print(json.dumps({"executed": rec, "portfolio": pf}, indent=2))
    else:
        print("EXECUTED (paper_local): %s %s %s @ $%.2f. Cash: $%.2f, Equity: $%.2f." % (
            side.upper(), int(qty) if qty == int(qty) else qty, sym, fill_px, pf["cash"], pf["equity"]))
    return 0


def _apply_close(pf, journal_path, sym, qty, close_px, reason="manual", date_s=None):
    positions = pf.get("positions") or []
    idx = next((i for i, p in enumerate(positions) if str(p.get("symbol")).upper() == sym), None)
    if idx is None:
        raise BrokerError("no open position for %s" % sym)
    pos = positions[idx]
    held = float(pos["qty"])
    sell_q = held if qty is None else float(qty)
    if sell_q <= 0 or sell_q > held + 1e-9:
        raise BrokerError("close qty %s invalid for %s (held %s)" % (sell_q, sym, held))

    entry = float(pos["entry"])
    stop = pos.get("stop")
    proceeds = round(sell_q * close_px, 2)
    pnl = round((close_px - entry) * sell_q, 2)
    r_mult = round((close_px - entry) / (entry - float(stop)), 2) if (stop is not None and entry > float(stop)) else None

    pf["cash"] = round(float(pf["cash"]) + proceeds, 2)
    rem = held - sell_q
    if rem <= 1e-9:
        positions.pop(idx)
    else:
        pos["qty"] = int(rem) if rem == int(rem) else rem
        if stop is not None:
            pos["max_loss"] = round(rem * max(0.0, entry - float(stop)), 2)

    jdoc = read_json(journal_path) or {"trades": []}
    entry_rec = {
        "symbol": sym,
        "qty": int(sell_q) if sell_q == int(sell_q) else sell_q,
        "entry": entry,
        "exit": round(close_px, 2),
        "stop": stop,
        "target": pos.get("target"),
        "entry_date": pos.get("entry_date"),
        "exit_date": date_s or today_iso(),
        "reason": reason,
        "pnl_usd": pnl,
        "r_multiple": r_mult,
    }
    jdoc.setdefault("trades", []).append(entry_rec)
    write_json(journal_path, jdoc)
    return entry_rec


def cmd_close(a):
    pf = read_json(a.portfolio, required=True)
    sym = a.symbol.upper()
    date_s = today_iso(a.now)
    rec = _apply_close(pf, a.journal, sym, a.qty, float(a.price), reason=a.reason, date_s=date_s)
    recompute_equity(pf)
    write_json(a.portfolio, pf)
    append_state(a.state, {"at": now_utc_iso(), "action": "closed_local", "symbol": sym,
                           "qty": rec["qty"], "price": rec["exit"], "pnl_usd": rec["pnl_usd"],
                           "reason": a.reason})
    if a.json:
        print(json.dumps({"closed": rec, "portfolio": pf}, indent=2))
    else:
        r_s = (" (%+.2fR)" % rec["r_multiple"]) if rec["r_multiple"] is not None else ""
        print("CLOSED %s %s @ $%.2f [%s]: P&L $%+.2f%s. Cash: $%.2f, Equity: $%.2f." % (
            rec["qty"], sym, rec["exit"], a.reason, rec["pnl_usd"], r_s, pf["cash"], pf["equity"]))
    return 0


def cmd_status(a):
    cfg = read_json(a.config) or {}
    pf = read_json(a.portfolio) or init_portfolio(cfg)
    pdoc = read_json(a.prices) or {}
    prices = pdoc.get("prices", pdoc) if isinstance(pdoc, dict) else {}
    today_s = today_iso(a.now)
    today_d = datetime.date.fromisoformat(today_s)

    total_unrl = 0.0
    total_heat = 0.0
    pos_rows = []
    for p in pf.get("positions") or []:
        sym = str(p.get("symbol") or p.get("ticker") or "").upper()
        qty = float(p.get("qty") or 0.0)
        entry = float(p.get("entry") or 0.0)
        cur = float(prices.get(sym) or p.get("last_price") or entry)
        unrl = round((cur - entry) * qty, 2)
        total_unrl += unrl
        stop = p.get("stop")
        target = p.get("target")
        heat = round(qty * max(0.0, entry - float(stop)), 2) if stop is not None else 0.0
        total_heat += heat
        flags = []
        if stop is not None and cur <= float(stop):
            flags.append("STOP_HIT")
        if target is not None and cur >= float(target):
            flags.append("TARGET_HIT")
        if p.get("exit_by_date") and today_s >= str(p["exit_by_date"]):
            flags.append("TIME_STOP_DUE")
        days_held = None
        if p.get("entry_date"):
            try:
                days_held = (today_d - datetime.date.fromisoformat(str(p["entry_date"]))).days
            except ValueError:
                pass
        pos_rows.append({
            "symbol": sym, "qty": qty, "entry": entry, "price": cur,
            "unrealized_pnl": unrl, "stop": stop, "target": target,
            "heat_usd": heat, "days_held": days_held,
            "exit_by_date": p.get("exit_by_date"), "flags": flags,
        })

    cash = float(pf.get("cash") or 0.0)
    equity = round(cash + sum(r["qty"] * r["price"] for r in pos_rows), 2)
    heat_pct = round(100.0 * total_heat / equity, 2) if equity > 0 else 0.0
    out = {
        "as_of": today_s,
        "cash": round(cash, 2),
        "equity": equity,
        "open_positions": len(pos_rows),
        "total_unrealized_pnl": round(total_unrl, 2),
        "total_heat_usd": round(total_heat, 2),
        "total_heat_pct": heat_pct,
        "positions": pos_rows,
    }
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        print("Paper Portfolio (%s): Equity $%.2f | Cash $%.2f | Open %d | Heat $%.2f (%.2f%%) | Unrl P&L $%+.2f" % (
            today_s, equity, cash, len(pos_rows), total_heat, heat_pct, total_unrl))
        for r in pos_rows:
            fl = ("  [" + ", ".join(r["flags"]) + "]") if r["flags"] else ""
            print("  %-6s %s sh  entry $%.2f -> $%.2f  P&L $%+.2f  stop $%s  target $%s  exit_by %s%s" % (
                r["symbol"], r["qty"], r["entry"], r["price"], r["unrealized_pnl"],
                r["stop"], r["target"], r["exit_by_date"] or "-", fl))
        if not pos_rows:
            print("  (no open positions)")
    return 0


def cmd_close_ticket(a):
    pf = read_json(a.portfolio, required=True)
    sym = a.symbol.upper()
    pos = next((p for p in (pf.get("positions") or []) if str(p.get("symbol")).upper() == sym), None)
    if not pos or float(pos.get("qty") or 0) <= 0:
        raise BrokerError("no open position for %s in %s" % (sym, a.portfolio))
    qty = a.qty if a.qty is not None else pos["qty"]
    order = {
        "symbol": sym,
        "side": "sell",
        "qty": qty,
        "type": "market",
        "time_in_force": "gtc",
        "plan": {"entry": pos.get("last_price") or pos.get("entry"), "reason": a.reason or "manual_exit"},
    }
    doc = {"created_by": "swing-broker", "created_at": now_utc_iso(), "orders": [order]}
    write_json(a.out, doc)
    print("Built close ticket for %s %s -> %s. Run swing-risk, then approve." % (qty, sym, a.out))
    return 0


def cmd_fill(a):
    cfg = read_json(a.config) or {}
    pf = read_json(a.portfolio) or init_portfolio(cfg)
    pf.setdefault("positions", [])
    sym = a.symbol.upper()
    side = a.side.lower()
    qty = float(a.qty)
    px = float(a.price)
    date_s = a.date or today_iso(a.now)

    if side == "buy":
        pf["cash"] = round(float(pf["cash"]) - qty * px, 2)
        pf["positions"].append({
            "symbol": sym,
            "qty": int(qty) if qty == int(qty) else qty,
            "entry": round(px, 2),
            "last_price": round(px, 2),
            "stop": a.stop,
            "target": a.target,
            "max_loss": round(qty * max(0.0, px - a.stop), 2) if a.stop else None,
            "entry_date": date_s,
            "exit_by_date": a.exit_by_date,
        })
    else:
        _apply_close(pf, a.journal, sym, qty, px, reason="alpaca_fill", date_s=date_s)
    recompute_equity(pf)
    write_json(a.portfolio, pf)
    append_state(a.state, {"at": now_utc_iso(), "action": "submitted", "mode": "alpaca",
                           "symbol": sym, "side": side, "qty": qty, "price": px})
    print("Recorded %s fill: %s %s @ $%.2f. Cash: $%.2f, Equity: $%.2f." % (
        side.upper(), qty, sym, px, pf["cash"], pf["equity"]))
    return 0


def cmd_alpaca_status(a):
    cfg = read_json(a.config) or {}
    if not cfg.get("paper", True):
        raise BrokerError("alpaca-status only runs in paper mode (paper: true)")
    creds = load_alpaca_env(a.env_file)
    acct = alpaca_request("GET", "/v2/account", creds)
    positions = alpaca_request("GET", "/v2/positions", creds)
    orders = alpaca_request("GET", "/v2/orders?status=open", creds)
    out = {
        "account_number": acct.get("account_number"),
        "status": acct.get("status"),
        "currency": acct.get("currency"),
        "cash": acct.get("cash"),
        "equity": acct.get("equity"),
        "buying_power": acct.get("buying_power"),
        "positions": positions,
        "open_orders": orders,
    }
    if a.json:
        print(json.dumps(out, indent=2))
    else:
        print("Alpaca Paper (%s | %s): Equity $%s | Cash $%s | Buying Power $%s" % (
            out["account_number"], out["status"], out["equity"], out["cash"], out["buying_power"]))
        print("Open positions (%d):" % len(positions))
        for p in positions:
            print("  %-6s %s sh  avg $%s -> $%s  P&L $%s" % (
                p.get("symbol"), p.get("qty"), p.get("avg_entry_price"),
                p.get("current_price"), p.get("unrealized_pl")))
        print("Open orders (%d):" % len(orders))
        for o in orders:
            print("  %s %s %s (%s, %s) [%s] id=%s" % (
                str(o.get("side", "")).upper(), o.get("qty"), o.get("symbol"),
                o.get("type"), o.get("time_in_force"), o.get("status"), o.get("id")))
    return 0


def cmd_execute_alpaca(a):
    cfg = read_json(a.config) or {}
    if not cfg.get("paper", True):
        raise BrokerError("execute-alpaca only runs in paper mode (paper: true)")
    odoc = read_json(a.orders, required=True)
    order = _pick_order(odoc, a.index)
    risk_doc = read_json(a.risk, required=True)
    state_doc = read_json(a.state)
    st, rv, _ = status_of(order, risk_doc, state_doc)
    if rv is None or rv.get("verdict") != "PASS":
        raise BrokerError("order #%d did not PASS swing-risk" % a.index)
    if st != "APPROVED":
        raise BrokerError("order #%d status is %s (must be APPROVED via approve --reply 'yes ...')" % (a.index, st))

    creds = load_alpaca_env(a.env_file)
    payload = alpaca_order_payload(order)
    resp = alpaca_request("POST", "/v2/orders", creds, payload=payload)
    fp = fingerprint(order)
    rec = {
        "at": now_utc_iso(),
        "action": "submitted",
        "mode": "alpaca_paper",
        "fingerprint": fp,
        "order_id": resp.get("id"),
        "symbol": str(order["symbol"]).upper(),
        "side": str(order["side"]).lower(),
        "qty": order.get("qty"),
        "status": resp.get("status"),
    }
    append_state(a.state, rec)
    if a.json:
        print(json.dumps({"submitted": rec, "alpaca_response": resp}, indent=2))
    else:
        print("SUBMITTED (Alpaca Paper): %s %s %s (%s, %s) -> id=%s status=%s" % (
            payload["side"].upper(), payload.get("qty", payload.get("notional")), payload["symbol"],
            payload["type"], payload["time_in_force"], resp.get("id"), resp.get("status")))
    return 0


def _collect_bracket_levels(orders):
    """Extract open sell stop/target prices per symbol from flat or nested orders."""
    stops, targets = {}, {}

    def walk(o):
        if not isinstance(o, dict):
            return
        sym = str(o.get("symbol") or "").upper()
        side = str(o.get("side") or "").lower()
        otype = str(o.get("type") or o.get("order_type") or "").lower()
        if sym and side == "sell":
            if o.get("stop_price") is not None and otype in ("stop", "stop_limit"):
                stops[sym] = round(float(o["stop_price"]), 2)
            elif o.get("limit_price") is not None and otype == "limit":
                targets[sym] = round(float(o["limit_price"]), 2)
        for leg in (o.get("legs") or []):
            walk(leg)

    for ord_item in (orders or []):
        walk(ord_item)
    return stops, targets


def cmd_alpaca_sync(a):
    cfg = read_json(a.config) or {}
    if not cfg.get("paper", True):
        raise BrokerError("alpaca-sync only runs in paper mode (paper: true)")
    creds = load_alpaca_env(a.env_file)
    acct = alpaca_request("GET", "/v2/account", creds)
    raw_positions = alpaca_request("GET", "/v2/positions", creds)
    open_orders = alpaca_request("GET", "/v2/orders?status=open&nested=true", creds)
    stops, targets = _collect_bracket_levels(open_orders)

    existing_pf = read_json(a.portfolio) or {}
    existing_by_sym = {
        str(p.get("symbol") or p.get("ticker") or "").upper(): p
        for p in (existing_pf.get("positions") or [])
    }

    cash = round(float(acct.get("cash") or 0.0), 2)
    equity = round(float(acct.get("equity") or cash), 2)
    starting_budget = float(existing_pf.get("starting_budget") or equity)

    positions = []
    for p in (raw_positions or []):
        sym = str(p.get("symbol") or "").upper()
        qty = float(p.get("qty") or 0.0)
        if not sym or qty <= 0:
            continue
        entry = round(float(p.get("avg_entry_price") or 0.0), 2)
        last_px = round(float(p.get("current_price") or entry), 2)
        prev = existing_by_sym.get(sym, {})
        stop = stops.get(sym, prev.get("stop"))
        target = targets.get(sym, prev.get("target"))
        max_loss = round(qty * max(0.0, entry - float(stop)), 2) if stop is not None else None
        pos_doc = {
            "symbol": sym,
            "qty": int(qty) if qty == int(qty) else qty,
            "entry": entry,
            "last_price": last_px,
            "stop": stop,
            "target": target,
            "max_loss": max_loss,
        }
        for k in ("entry_date", "max_hold_days", "exit_by_date", "earnings_date", "trail_rule"):
            if prev.get(k) is not None:
                pos_doc[k] = prev[k]
        positions.append(pos_doc)

    pf = {
        "source": "alpaca_paper",
        "account_number": acct.get("account_number"),
        "cash": cash,
        "equity": equity,
        "starting_budget": round(starting_budget, 2),
        "positions": positions,
        "updated_at": now_utc_iso(),
    }
    write_json(a.portfolio, pf)
    if a.json:
        print(json.dumps(pf, indent=2))
    else:
        print("Synced Alpaca Paper %s -> %s: Cash $%.2f, Equity $%.2f, Open %d position(s)." % (
            pf.get("account_number") or "?", a.portfolio, cash, equity, len(positions)))
    return 0


def cmd_protect_alpaca(a):
    cfg = read_json(a.config) or {}
    if not cfg.get("paper", True):
        raise BrokerError("protect-alpaca only runs in paper mode (paper: true)")
    sym = a.symbol.upper()
    qty = float(a.qty)
    stop = float(a.stop)
    target = float(a.target)
    if qty <= 0:
        raise BrokerError("qty must be > 0")
    if stop <= 0 or target <= 0 or stop >= target:
        raise BrokerError("requires 0 < stop ($%s) < target ($%s)" % (stop, target))

    creds = load_alpaca_env(a.env_file)
    payload = {
        "symbol": sym,
        "side": "sell",
        "qty": _norm_num(qty),
        "type": "limit",
        "time_in_force": "gtc",
        "order_class": "oco",
        "take_profit": {"limit_price": _norm_num(target)},
        "stop_loss": {"stop_price": _norm_num(stop)},
    }
    resp = alpaca_request("POST", "/v2/orders", creds, payload=payload)
    rec = {
        "at": now_utc_iso(),
        "action": "protected_oco",
        "mode": "alpaca_paper",
        "order_id": resp.get("id"),
        "symbol": sym,
        "qty": qty,
        "stop": stop,
        "target": target,
        "status": resp.get("status"),
    }
    append_state(a.state, rec)
    if a.json:
        print(json.dumps({"protected": rec, "alpaca_response": resp}, indent=2))
    else:
        print("PROTECTED (Alpaca Paper GTC OCO): SELL %s %s stop $%s / target $%s -> id=%s status=%s" % (
            _norm_num(qty), sym, _norm_num(stop), _norm_num(target), resp.get("id"), resp.get("status")))
    return 0


def cmd_log(a):
    st = read_json(a.state) or {}
    jdoc = read_json(a.journal) or {}
    hist = st.get("history") or []
    trades = jdoc.get("trades") or []
    if a.json:
        print(json.dumps({"history": hist, "trades": trades}, indent=2))
        return 0
    print("Broker history (%d event(s)):" % len(hist))
    for h in hist[-20:]:
        print("  %s  %-12s  %-6s  %s" % (h.get("at"), h.get("action"), h.get("symbol", ""), h.get("fingerprint", "")))
    print("Trade journal (%d closed trade(s)):" % len(trades))
    for t in trades[-20:]:
        print("  %s..%s  %-6s  %s sh  $%.2f -> $%.2f  P&L $%+.2f (%sR) [%s]" % (
            t.get("entry_date"), t.get("exit_date"), t["symbol"], t["qty"],
            t["entry"], t["exit"], t["pnl_usd"], t.get("r_multiple"), t.get("reason")))
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    def common(p):
        p.add_argument("--orders", default="trader/orders.json")
        p.add_argument("--risk", default="trader/risk.json")
        p.add_argument("--state", default="trader/broker_state.json")
        p.add_argument("--config", default="trader/config.json")
        p.add_argument("--portfolio", default="trader/portfolio.json")
        p.add_argument("--journal", default="trader/trade_journal.json")
        p.add_argument("--json", action="store_true")

    p = sub.add_parser("show", help="show tickets and READY/BLOCKED status")
    common(p)

    p = sub.add_parser("approve", help="record explicit user yes for an order")
    common(p)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--reply", required=True)

    p = sub.add_parser("decline", help="decline an order")
    common(p)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--reason")

    p = sub.add_parser("execute-local", help="execute an approved order on paper_local portfolio")
    common(p)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--price", type=float)
    p.add_argument("--now")

    p = sub.add_parser("status", help="mark paper_local positions to market")
    common(p)
    p.add_argument("--prices", default="trader/prices.json")
    p.add_argument("--now")

    p = sub.add_parser("close", help="close a paper_local position and record to trade_journal.json")
    common(p)
    p.add_argument("symbol")
    p.add_argument("--price", type=float, required=True)
    p.add_argument("--qty", type=float)
    p.add_argument("--reason", default="manual", choices=["target", "stop", "time_stop", "manual"])
    p.add_argument("--now")

    p = sub.add_parser("close-ticket", help="build a GTC sell ticket in trader/orders.json")
    common(p)
    p.add_argument("symbol")
    p.add_argument("--qty", type=float)
    p.add_argument("--reason", default="manual_exit")
    p.add_argument("--out", default="trader/orders.json")

    p = sub.add_parser("fill", help="record an external Alpaca paper fill into portfolio.json")
    common(p)
    p.add_argument("--symbol", required=True)
    p.add_argument("--side", required=True, choices=["buy", "sell"])
    p.add_argument("--qty", type=float, required=True)
    p.add_argument("--price", type=float, required=True)
    p.add_argument("--stop", type=float)
    p.add_argument("--target", type=float)
    p.add_argument("--exit-by-date")
    p.add_argument("--date")
    p.add_argument("--now")

    p = sub.add_parser("log", help="show broker history and closed trade journal")
    common(p)

    p = sub.add_parser("alpaca-status", help="check live Alpaca Paper account, positions and open orders")
    common(p)
    p.add_argument("--env-file", default="trader/alpaca.env")

    p = sub.add_parser("execute-alpaca", help="submit an approved order to Alpaca Paper API")
    common(p)
    p.add_argument("--index", type=int, default=0)
    p.add_argument("--env-file", default="trader/alpaca.env")

    p = sub.add_parser("alpaca-sync", help="sync Alpaca Paper account and positions into trader/portfolio.json")
    common(p)
    p.add_argument("--env-file", default="trader/alpaca.env")

    p = sub.add_parser("protect-alpaca", help="attach a GTC OCO stop-loss + take-profit to an open Alpaca position")
    common(p)
    p.add_argument("symbol")
    p.add_argument("--qty", type=float, required=True)
    p.add_argument("--stop", type=float, required=True)
    p.add_argument("--target", type=float, required=True)
    p.add_argument("--env-file", default="trader/alpaca.env")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return {
            "show": cmd_show, "approve": cmd_approve, "decline": cmd_decline,
            "execute-local": cmd_execute_local, "status": cmd_status,
            "close": cmd_close, "close-ticket": cmd_close_ticket,
            "fill": cmd_fill, "log": cmd_log,
            "alpaca-status": cmd_alpaca_status, "execute-alpaca": cmd_execute_alpaca,
            "alpaca-sync": cmd_alpaca_sync, "protect-alpaca": cmd_protect_alpaca,
        }[a.cmd](a)
    except BrokerError as e:
        print("broker: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
