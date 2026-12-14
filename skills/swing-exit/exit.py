#!/usr/bin/env python3
"""Swing exit planner for swing-exit. Standard library only.

Computes long-only stop-loss, take-profit, daily ATR(14), max holding horizon
(exit_by_date using NYSE trading calendar), optional trailing stop rule, and
earnings-window guard, writing trader/plan.json.

    python3 exit.py plan --stop swing-low --target 2R --write
    python3 exit.py plan --symbol NVDA --entry 142.50 --stop atr:1.5 --target 3R --write
    python3 exit.py plan --stop ema20 --target 2R --trail ema20 --earnings 2026-11-18 --before-earnings --write
"""

import argparse
import datetime
import gzip
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; swing-trader-skill/1.0)"
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
BACKOFF = 2.0
SLEEP = time.sleep

NYSE_HOLIDAYS = {
    "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
    "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    "2027-01-01", "2027-01-18", "2027-02-15", "2027-03-26", "2027-05-31",
    "2027-06-18", "2027-07-05", "2027-09-06", "2027-11-25", "2027-12-24",
}
NYSE_EARLY_CLOSE = {"2026-11-27", "2026-12-24", "2027-11-26"}
OPEN = datetime.time(9, 30)
CLOSE = datetime.time(16, 0)
EARLY = datetime.time(13, 0)


class ExitError(Exception):
    pass


# ---------------------------------------------------------------- time & calendar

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


def ts_to_eastern(ts):
    return to_eastern(datetime.datetime.fromtimestamp(int(ts), datetime.timezone.utc).replace(tzinfo=None))


def parse_now(text):
    if not text:
        return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0, tzinfo=None)
    t = text.strip().replace("Z", "+00:00")
    try:
        dt = datetime.datetime.fromisoformat(t)
    except ValueError:
        raise ExitError('--now wants a time like "2026-10-19 16:05" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d):
    return d.weekday() < 5 and d.isoformat() not in NYSE_HOLIDAYS


def session(d):
    if not trading_day(d):
        return None
    return OPEN, (EARLY if d.isoformat() in NYSE_EARLY_CLOSE else CLOSE)


def add_trading_days(start_date, n):
    """Return the NYSE trading date N trading days after start_date."""
    if n < 0:
        raise ExitError("max_hold_days must be >= 0")
    d = start_date
    count = 0
    while count < n:
        d += datetime.timedelta(days=1)
        if trading_day(d):
            count += 1
    return d


def trading_days_between(start_date, end_date):
    """Number of trading days strictly after start_date up to and including end_date."""
    if end_date <= start_date:
        return 0
    d = start_date
    count = 0
    while d < end_date:
        d += datetime.timedelta(days=1)
        if trading_day(d):
            count += 1
    return count


def prev_trading_day(d):
    cur = d - datetime.timedelta(days=1)
    while not trading_day(cur):
        cur -= datetime.timedelta(days=1)
    return cur


# ---------------------------------------------------------------- market data

def to_yahoo(sym):
    return sym.upper().replace(".", "-")


def _ssl_context():
    ca = ssl.get_default_verify_paths().cafile
    if not ca and os.path.isfile("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def yahoo_get(path):
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            req = urllib.request.Request(host + path, headers={"User-Agent": UA, "Accept": "*/*"})
            try:
                with urllib.request.urlopen(req, timeout=20, context=_ssl_context()) as r:
                    return r.read().decode("utf-8", "replace")
            except urllib.error.HTTPError as e:
                last = "HTTP %d" % e.code
                try:
                    body = e.read().decode("utf-8", "replace") if 400 <= e.code < 500 and e.code != 429 else ""
                except Exception:
                    body = ""
                finally:
                    e.close()
                if e.code == 429:
                    saw_429 = True
                    continue
                if e.code >= 500:
                    continue
                if body.strip().startswith("{"):
                    return body
                raise ExitError("Yahoo answered %s" % last)
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise ExitError("Yahoo answered %s" % last)


def read_offline(path, sym):
    if os.path.isdir(path):
        candidates = [
            os.path.join(path, "%s.json" % sym.upper()),
            os.path.join(path, "%s.json.gz" % sym.upper()),
        ]
        target = next((p for p in candidates if os.path.isfile(p)), None)
        if not target:
            raise ExitError("no offline chart file for %s in %s" % (sym, path))
    else:
        target = path
    if not os.path.isfile(target):
        raise ExitError("offline file not found: %s" % target)
    if target.endswith(".gz"):
        with gzip.open(target, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(target, encoding="utf-8") as fh:
        return fh.read()


def load_daily_bars(sym, now_utc, offline=None):
    if offline:
        text = read_offline(offline, sym)
    else:
        text = yahoo_get("/v8/finance/chart/%s?range=6mo&interval=1d" % to_yahoo(sym))
    try:
        doc = json.loads(text)
        res = (doc["chart"].get("result") or [])
    except (ValueError, KeyError, TypeError):
        raise ExitError("Yahoo returned unexpected JSON for %s" % sym)
    if not res:
        raise ExitError("no daily chart data for %s" % sym)
    r0 = res[0]
    t_list = r0.get("timestamp") or []
    q = ((r0.get("indicators") or {}).get("quote") or [{}])[0] or {}
    opens, highs, lows, closes = q.get("open") or [], q.get("high") or [], q.get("low") or [], q.get("close") or []
    now_et = to_eastern(now_utc)
    today = now_et.date()
    s = session(today)
    today_done = s is None or now_et.time() >= s[1]
    out = {}
    for i, ts in enumerate(t_list):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        d = ts_to_eastern(ts).date()
        if d > today or (d == today and not today_done):
            continue
        cf = float(c)
        out[d] = {
            "date": d.isoformat(),
            "open": float(opens[i]) if i < len(opens) and opens[i] is not None else cf,
            "high": float(highs[i]) if i < len(highs) and highs[i] is not None else cf,
            "low": float(lows[i]) if i < len(lows) and lows[i] is not None else cf,
            "close": cf,
        }
    return [out[d] for d in sorted(out)]


def ema(values, period):
    if len(values) < period:
        return None
    val = sum(values[:period]) / float(period)
    k = 2.0 / (period + 1)
    for v in values[period:]:
        val = float(v) * k + val * (1.0 - k)
    return val


def atr14(bars, n=14):
    if len(bars) < n + 1:
        return None
    trs = []
    for i in range(1, len(bars)):
        hi, lo, pc = bars[i]["high"], bars[i]["low"], bars[i - 1]["close"]
        trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    val = sum(trs[:n]) / float(n)
    for tr in trs[n:]:
        val = (val * (n - 1) + tr) / float(n)
    return val


# ---------------------------------------------------------------- rules & math

def r2(x):
    return round(float(x) + 1e-12, 2)


def parse_stop(text):
    t = (text or "swing-low").strip().lower()
    if t == "swing-low":
        return "swing-low", 10
    m = re.fullmatch(r"swing-low:(\d+)", t)
    if m:
        n = int(m.group(1))
        if n < 2:
            raise ExitError("swing-low:N requires N >= 2")
        return "swing-low", n
    m = re.fullmatch(r"atr:(\d+(?:\.\d+)?)", t)
    if m:
        k = float(m.group(1))
        if k <= 0:
            raise ExitError("atr:K requires K > 0")
        return "atr", k
    if t in ("ema20", "ema50"):
        return t, None
    m = re.fullmatch(r"pct:(\d+(?:\.\d+)?)", t)
    if m:
        pct = float(m.group(1))
        if not (0 < pct < 100):
            raise ExitError("pct:X must be between 0 and 100")
        return "pct", pct
    m = re.fullmatch(r"price:(\d+(?:\.\d+)?)", t)
    if m:
        p = float(m.group(1))
        if p <= 0:
            raise ExitError("price:X must be > 0")
        return "price", p
    raise ExitError("unknown --stop %r (use swing-low[:N], atr:K, ema20, ema50, pct:X, price:X)" % text)


def parse_target(text):
    t = (text or "2R").strip()
    m = re.fullmatch(r"(\d+(?:\.\d+)?)[rR]", t)
    if m:
        r = float(m.group(1))
        if r <= 0:
            raise ExitError("target R must be > 0")
        return "R", r
    m = re.fullmatch(r"price:(\d+(?:\.\d+)?)", t.lower())
    if m:
        p = float(m.group(1))
        if p <= 0:
            raise ExitError("target price:X must be > 0")
        return "price", p
    m = re.fullmatch(r"pct:(\d+(?:\.\d+)?)", t.lower())
    if m:
        pct = float(m.group(1))
        if pct <= 0:
            raise ExitError("target pct:X must be > 0")
        return "pct", pct
    raise ExitError("unknown --target %r (use 2R, 3R, price:X, pct:X)" % text)


def parse_trail(text):
    t = (text or "none").strip().lower()
    if t in ("none", "ema20"):
        return t
    if re.fullmatch(r"atr:\d+(?:\.\d+)?", t):
        return t
    raise ExitError("unknown --trail %r (use none, ema20, atr:2)" % text)


def compute_plan(symbol, entry, entry_date_str, stop_text, target_text, bars=None,
                 max_hold_days=15, trail="none", earnings_date=None, before_earnings=False,
                 setup="breakout_20d", min_rr=None):
    if entry <= 0:
        raise ExitError("entry price must be > 0")
    entry = r2(entry)
    stop_kind, stop_param = parse_stop(stop_text)
    target_kind, target_param = parse_target(target_text)
    trail_rule = parse_trail(trail)

    atr_val = atr14(bars, 14) if bars else None
    closes = [b["close"] for b in bars] if bars else []
    lows = [b["low"] for b in bars] if bars else []
    e20 = ema(closes, 20) if closes else None
    e50 = ema(closes, 50) if closes else None

    if stop_kind == "swing-low":
        if not bars or len(lows) < stop_param:
            raise ExitError("need at least %d daily bars for swing-low:%d stop" % (stop_param, stop_param))
        raw_low = min(lows[-stop_param:])
        pad = 0.25 * atr_val if atr_val is not None else 0.0
        stop = r2(raw_low - pad)
    elif stop_kind == "atr":
        if atr_val is None:
            raise ExitError("need at least 15 daily bars for atr:%s stop" % stop_param)
        stop = r2(entry - stop_param * atr_val)
    elif stop_kind == "ema20":
        if e20 is None:
            raise ExitError("need at least 20 daily bars for ema20 stop")
        pad = 0.25 * atr_val if atr_val is not None else 0.0
        stop = r2(e20 - pad)
    elif stop_kind == "ema50":
        if e50 is None:
            raise ExitError("need at least 50 daily bars for ema50 stop")
        pad = 0.25 * atr_val if atr_val is not None else 0.0
        stop = r2(e50 - pad)
    elif stop_kind == "pct":
        stop = r2(entry * (1.0 - stop_param / 100.0))
    else:  # price
        stop = r2(stop_param)

    if stop >= entry:
        raise ExitError("computed stop $%.2f is not below long entry $%.2f (adjust --stop)" % (stop, entry))
    if stop <= 0:
        raise ExitError("computed stop $%.2f must be positive" % stop)

    risk = r2(entry - stop)
    if target_kind == "R":
        target = r2(entry + target_param * risk)
    elif target_kind == "pct":
        target = r2(entry * (1.0 + target_param / 100.0))
    else:
        target = r2(target_param)

    if target <= entry:
        raise ExitError("target $%.2f must be above long entry $%.2f" % (target, entry))

    rr = round((target - entry) / risk, 2)
    warnings = []
    if min_rr and rr < min_rr:
        warnings.append("reward:risk %.2fR is below config min_reward_risk %.2fR" % (rr, min_rr))

    entry_d = datetime.date.fromisoformat(entry_date_str)
    exit_d = add_trading_days(entry_d, int(max_hold_days))
    eff_hold = int(max_hold_days)

    earn_str = None
    if earnings_date:
        try:
            earn_d = datetime.date.fromisoformat(earnings_date)
        except ValueError:
            raise ExitError("--earnings must be YYYY-MM-DD")
        earn_str = earn_d.isoformat()
        if earn_d <= entry_d:
            warnings.append("earnings date %s is on or before entry date %s" % (earn_str, entry_date_str))
        elif earn_d <= exit_d:
            if before_earnings:
                clamped = prev_trading_day(earn_d)
                if clamped >= entry_d:
                    exit_d = clamped
                    eff_hold = trading_days_between(entry_d, exit_d)
                else:
                    warnings.append("earnings %s is too close to clamp exit_by_date" % earn_str)
            else:
                warnings.append("earnings %s falls before exit_by_date %s (overnight gap risk)" % (
                    earn_str, exit_d.isoformat()))

    return {
        "symbol": symbol.upper(),
        "side": "buy",
        "setup": setup,
        "entry": entry,
        "stop": stop,
        "target": target,
        "risk_per_share": risk,
        "reward_risk": rr,
        "stop_rule": stop_text,
        "target_rule": target_text,
        "atr14": r2(atr_val) if atr_val is not None else None,
        "entry_date": entry_date_str,
        "max_hold_days": eff_hold,
        "exit_by_date": exit_d.isoformat(),
        "trail_rule": trail_rule,
        "earnings_date": earn_str,
        "time_in_force": "gtc",
        "warnings": warnings,
    }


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


def cmd_plan(a):
    now = parse_now(a.now)
    cfg = read_json(a.config) or {}
    entry_doc = read_json(a.entry_file) if not (a.symbol and a.entry) else None

    symbol = (a.symbol or (entry_doc or {}).get("symbol") or "").upper()
    if not symbol:
        raise ExitError("pass --symbol TICKER --entry PRICE, or run swing-entry --write first")

    entry_price = a.entry if a.entry is not None else (entry_doc or {}).get("entry_price")
    if entry_price is None:
        raise ExitError("no entry price (pass --entry PRICE or run swing-entry --write)")

    entry_date = a.entry_date or (entry_doc or {}).get("entry_date") or to_eastern(now).date().isoformat()
    setup = a.setup or (entry_doc or {}).get("setup") or "breakout_20d"
    if setup == "breakout":
        setup = "breakout_20d"
    elif setup == "pullback":
        setup = "pullback_ema20"

    hold_days = a.max_hold_days
    if hold_days is None:
        hold_days = (entry_doc or {}).get("suggested_hold_days") or cfg.get("default_max_hold_days") or 15

    bars = None
    if not a.skip_bars:
        bars = load_daily_bars(symbol, now, offline=a.offline)

    plan = compute_plan(
        symbol=symbol,
        entry=float(entry_price),
        entry_date_str=entry_date,
        stop_text=a.stop,
        target_text=a.target,
        bars=bars,
        max_hold_days=int(hold_days),
        trail=a.trail,
        earnings_date=a.earnings,
        before_earnings=a.before_earnings,
        setup=setup,
        min_rr=cfg.get("min_reward_risk"),
    )

    if a.write:
        write_json(a.out, plan)
    if a.json:
        print(json.dumps(plan, indent=2))
    else:
        print("Swing plan for %s (GTC long):" % plan["symbol"])
        print("  Entry:  $%.2f (%s)" % (plan["entry"], plan["entry_date"]))
        print("  Stop:   $%.2f (-$%.2f/sh, %s)" % (plan["stop"], plan["risk_per_share"], plan["stop_rule"]))
        print("  Target: $%.2f (+%.2fR, %s)" % (plan["target"], plan["reward_risk"], plan["target_rule"]))
        print("  Hold:   up to %d trading days -> exit_by %s (trail: %s)" % (
            plan["max_hold_days"], plan["exit_by_date"], plan["trail_rule"]))
        if plan["atr14"] is not None:
            print("  ATR14:  $%.2f" % plan["atr14"])
        if plan["earnings_date"]:
            print("  Earnings: %s" % plan["earnings_date"])
        for w in plan["warnings"]:
            print("  WARNING: " + w)
        if a.write:
            print("Wrote %s. Next: run swing-timemachine." % a.out)
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("plan", help="build a swing exit plan (stop, target, max hold)")
    p.add_argument("--symbol")
    p.add_argument("--entry", type=float)
    p.add_argument("--entry-date")
    p.add_argument("--setup")
    p.add_argument("--stop", default="swing-low",
                   help="swing-low[:N], atr:K, ema20, ema50, pct:X, price:X")
    p.add_argument("--target", default="2R", help="NR (e.g. 2R, 3R), price:X, pct:X")
    p.add_argument("--max-hold-days", type=int)
    p.add_argument("--trail", default="none", help="none, ema20, atr:2")
    p.add_argument("--earnings", metavar="YYYY-MM-DD")
    p.add_argument("--before-earnings", action="store_true",
                   help="clamp exit_by_date to 1 trading day before earnings")
    p.add_argument("--entry-file", default="trader/entry.json")
    p.add_argument("--config", default="trader/config.json")
    p.add_argument("--offline", metavar="PATH")
    p.add_argument("--skip-bars", action="store_true",
                   help="skip loading daily bars (only valid with price:X or pct:X stop)")
    p.add_argument("--now")
    p.add_argument("--write", action="store_true", help="write trader/plan.json")
    p.add_argument("--out", default="trader/plan.json")
    p.add_argument("--json", action="store_true")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return {"plan": cmd_plan}[a.cmd](a)
    except ExitError as e:
        print("exit: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
