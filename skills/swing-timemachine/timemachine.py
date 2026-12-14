#!/usr/bin/env python3
"""Multi-day Swing Time Machine for swing-timemachine. Standard library only.

Replays a planned swing trade across N trading days on 2-5 years of daily OHLCV
bars (Yahoo Finance range=5y&interval=1d):
  1. Monte Carlo (10,000 paths by default) with explicit overnight gap modeling:
     each day draws (open/prev_close, high/open, low/open, close/open). If a
     gap opens at or below the stop, the simulated fill is at the gap open
     (producing actual slipped R <= -1.0), not the stop price.
  2. Historical setup replay across the past daily bars using the same stop %
     distance, target R, and max_hold_days (with real overnight gaps).
  3. ASCII fan chart of the 5th-95th percentile & median price paths over days.

    python3 timemachine.py run --write
    python3 timemachine.py run --symbol NVDA --entry 142.50 --stop 135.00 --target 157.50 --horizon 15 --write
    python3 timemachine.py chart --from trader/timemachine.json
"""

import argparse
import datetime
import gzip
import json
import os
import random
import ssl
import sys
import time
import urllib.error
import urllib.request

UA = "Mozilla/5.0 (compatible; swing-trader-skill/1.0)"
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
BACKOFF = 2.0
SLEEP = time.sleep
MIN_HISTORY_BARS = 120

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


class TimeMachineError(Exception):
    pass


# ---------------------------------------------------------------- time & data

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
        raise TimeMachineError('--now wants a time like "2026-10-19 16:05" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def session(d):
    if d.weekday() >= 5 or d.isoformat() in NYSE_HOLIDAYS:
        return None
    return OPEN, (EARLY if d.isoformat() in NYSE_EARLY_CLOSE else CLOSE)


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
                with urllib.request.urlopen(req, timeout=25, context=_ssl_context()) as r:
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
                raise TimeMachineError("Yahoo answered %s" % last)
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise TimeMachineError("Yahoo answered %s" % last)


def read_offline(path, sym):
    if os.path.isdir(path):
        candidates = [
            os.path.join(path, "%s.json" % sym.upper()),
            os.path.join(path, "%s.json.gz" % sym.upper()),
        ]
        target = next((p for p in candidates if os.path.isfile(p)), None)
        if not target:
            raise TimeMachineError("no offline chart file for %s in %s" % (sym, path))
    else:
        target = path
    if not os.path.isfile(target):
        raise TimeMachineError("offline file not found: %s" % target)
    if target.endswith(".gz"):
        with gzip.open(target, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(target, encoding="utf-8") as fh:
        return fh.read()


def load_daily_bars(sym, now_utc, offline=None):
    if offline:
        text = read_offline(offline, sym)
    else:
        text = yahoo_get("/v8/finance/chart/%s?range=5y&interval=1d" % to_yahoo(sym))
    try:
        doc = json.loads(text)
        res = (doc["chart"].get("result") or [])
    except (ValueError, KeyError, TypeError):
        raise TimeMachineError("Yahoo returned unexpected JSON for %s" % sym)
    if not res:
        raise TimeMachineError("no historical daily data for %s" % sym)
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
        o = opens[i] if i < len(opens) else None
        h = highs[i] if i < len(highs) else None
        l = lows[i] if i < len(lows) else None
        if None in (c, o, h, l) or min(float(c), float(o), float(h), float(l)) <= 0:
            continue
        d = ts_to_eastern(ts).date()
        if d > today or (d == today and not today_done):
            continue
        out[d] = {"date": d.isoformat(), "open": float(o), "high": float(h), "low": float(l), "close": float(c)}
    bars = [out[d] for d in sorted(out)]
    if len(bars) < MIN_HISTORY_BARS:
        raise TimeMachineError("%s has only %d daily bars (need at least %d)" % (sym, len(bars), MIN_HISTORY_BARS))
    return bars


# ---------------------------------------------------------------- simulation

def build_pool(bars):
    """Daily return tuples: (open/prev_close, high/open, low/open, close/open)."""
    pool = []
    for i in range(1, len(bars)):
        prev_c = bars[i - 1]["close"]
        b = bars[i]
        o, h, l, c = b["open"], b["high"], b["low"], b["close"]
        if prev_c <= 0 or o <= 0 or l > h:
            continue
        pool.append((o / prev_c, h / o, l / o, c / o))
    if len(pool) < 60:
        raise TimeMachineError("insufficient valid daily transitions (%d)" % len(pool))
    return pool


def simulate_path(pool, rng, entry, stop, target, horizon):
    """Run one Monte Carlo path of `horizon` days. Returns (outcome, r_val, exit_p, gap_stop, path)."""
    risk = entry - stop
    target_r = (target - entry) / risk
    cur_p = entry
    path = [entry]
    for _ in range(horizon):
        gap, hi, lo, cl = rng.choice(pool)
        open_p = cur_p * gap
        if open_p <= stop:
            r_val = (open_p - entry) / risk
            path.append(open_p)
            while len(path) <= horizon:
                path.append(open_p)
            return "stop", r_val, open_p, True, path
        if open_p >= target:
            r_val = (open_p - entry) / risk
            path.append(open_p)
            while len(path) <= horizon:
                path.append(open_p)
            return "target", r_val, open_p, False, path

        low_p = open_p * lo
        high_p = open_p * hi
        if low_p <= stop:
            path.append(stop)
            while len(path) <= horizon:
                path.append(stop)
            return "stop", -1.0, stop, False, path
        if high_p >= target:
            path.append(target)
            while len(path) <= horizon:
                path.append(target)
            return "target", target_r, target, False, path
        cur_p = open_p * cl
        path.append(cur_p)

    r_val = (cur_p - entry) / risk
    return "time_stop", r_val, cur_p, False, path


def pct_at(sorted_vals, q):
    if not sorted_vals:
        return 0.0
    idx = min(len(sorted_vals) - 1, max(0, int(q * len(sorted_vals))))
    return sorted_vals[idx]


def run_monte_carlo(pool, entry, stop, target, horizon=15, replays=10000, seed=19, fan_paths=2000):
    if stop >= entry or target <= entry:
        raise TimeMachineError("long trade requires stop < entry < target")
    rng = random.Random(seed)
    outcomes = {"target": 0, "stop": 0, "time_stop": 0}
    gap_stops = 0
    stop_rs = []
    all_rs = []
    final_prices = []
    for _ in range(replays):
        out, r_val, exit_p, gstop, _ = simulate_path(pool, rng, entry, stop, target, horizon)
        outcomes[out] += 1
        if out == "stop":
            stop_rs.append(r_val)
            if gstop:
                gap_stops += 1
        all_rs.append(r_val)
        final_prices.append(exit_p)

    # Fan chart paths with fresh deterministic RNG seeded identically
    fan_rng = random.Random(seed)
    day_buckets = [[] for _ in range(horizon + 1)]
    for _ in range(fan_paths):
        _, _, _, _, path = simulate_path(pool, fan_rng, entry, stop, target, horizon)
        for d_idx, px in enumerate(path):
            day_buckets[d_idx].append(px)
    fan = []
    for d_idx, vals in enumerate(day_buckets):
        sv = sorted(vals)
        fan.append({
            "day": d_idx,
            "p5": round(pct_at(sv, 0.05), 2),
            "p25": round(pct_at(sv, 0.25), 2),
            "median": round(pct_at(sv, 0.50), 2),
            "p75": round(pct_at(sv, 0.75), 2),
            "p95": round(pct_at(sv, 0.95), 2),
        })

    sf = sorted(final_prices)
    risk = entry - stop
    target_r = (target - entry) / risk
    decided = outcomes["target"] + outcomes["stop"]
    breakeven = 1.0 / (1.0 + target_r)
    avg_r = sum(all_rs) / float(len(all_rs))
    avg_stop_r = (sum(stop_rs) / float(len(stop_rs))) if stop_rs else -1.0

    if decided == 0:
        verdict = "No target/stop hits in simulation (check horizon or stop/target width)."
    else:
        win_share = outcomes["target"] / float(decided)
        diff_pp = (win_share - breakeven) * 100.0
        if abs(diff_pp) < 5.0:
            lean = "Close to break-even"
        elif diff_pp >= 15.0:
            lean = "Strongly toward the target"
        elif diff_pp >= 5.0:
            lean = "Leans toward the target"
        elif diff_pp <= -15.0:
            lean = "Strongly toward the stop"
        else:
            lean = "Leans toward the stop"
        verdict = "%s (target share %.1f%% vs %.1f%% break-even at %.2fR; avg R %+.2f)." % (
            lean, win_share * 100.0, breakeven * 100.0, target_r, avg_r)

    return {
        "replays": replays,
        "horizon": horizon,
        "seed": seed,
        "target_pct": round(100.0 * outcomes["target"] / replays, 1),
        "stop_pct": round(100.0 * outcomes["stop"] / replays, 1),
        "time_stop_pct": round(100.0 * outcomes["time_stop"] / replays, 1),
        "gap_stop_pct": round(100.0 * gap_stops / replays, 1),
        "avg_stop_r": round(avg_stop_r, 2),
        "avg_r": round(avg_r, 2),
        "median_close": round(pct_at(sf, 0.50), 2),
        "p5": round(pct_at(sf, 0.05), 2),
        "p95": round(pct_at(sf, 0.95), 2),
        "verdict": verdict,
        "fan": fan,
    }


def _ema_series(values, period):
    k = 2.0 / (period + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1.0 - k))
    return out


def historical_replay(bars, setup="breakout_20d", stop_pct=0.05, target_r=2.0, horizon=15):
    """Replay daily setup signals on historical bars with real overnight gaps."""
    if len(bars) < 60:
        return {"setup": setup, "trades": 0, "targets": 0, "stops": 0, "time_stops": 0,
                "gap_stops": 0, "avg_r": 0.0}
    closes = [b["close"] for b in bars]
    lows = [b["low"] for b in bars]
    ema20 = _ema_series(closes, 20)
    ema50 = _ema_series(closes, 50)

    is_pullback = "pullback" in (setup or "")
    trades, targets, stops, time_stops, gap_stops = 0, 0, 0, 0, 0
    rs = []
    i = 50
    while i < len(bars) - 2:
        c = closes[i]
        fired = False
        if is_pullback:
            touched = any(abs(lows[j] - ema20[j]) / ema20[j] <= 0.02 or lows[j] <= ema20[j] * 1.02
                          for j in range(max(0, i - 2), i + 1))
            if c > ema50[i] and touched and c > ema20[i] and c > closes[i - 1]:
                fired = True
        else:
            hi20 = max(closes[i - 20:i])
            if c > hi20 and c > ema50[i]:
                fired = True
        if not fired:
            i += 1
            continue

        entry = c
        stop = entry * (1.0 - stop_pct)
        risk = entry - stop
        if risk <= 0:
            i += 1
            continue
        target = entry + target_r * risk
        trades += 1

        exit_idx = min(len(bars) - 1, i + horizon)
        done = False
        for k in range(i + 1, min(len(bars), i + horizon + 1)):
            b = bars[k]
            if b["open"] <= stop:
                stops += 1
                gap_stops += 1
                rs.append((b["open"] - entry) / risk)
                exit_idx = k
                done = True
                break
            if b["open"] >= target:
                targets += 1
                rs.append((b["open"] - entry) / risk)
                exit_idx = k
                done = True
                break
            if b["low"] <= stop:
                stops += 1
                rs.append(-1.0)
                exit_idx = k
                done = True
                break
            if b["high"] >= target:
                targets += 1
                rs.append(target_r)
                exit_idx = k
                done = True
                break
        if not done:
            time_stops += 1
            rs.append((bars[exit_idx]["close"] - entry) / risk)
        i = exit_idx + 1

    return {
        "setup": "pullback_ema20" if is_pullback else "breakout_20d",
        "trades": trades,
        "targets": targets,
        "stops": stops,
        "time_stops": time_stops,
        "gap_stops": gap_stops,
        "avg_r": round(sum(rs) / float(len(rs)), 2) if rs else 0.0,
    }


def render_fan_chart(doc, width=60, height=14):
    fan = doc.get("fan") or []
    if not fan:
        return "No fan chart data."
    entry = doc["entry"]
    stop = doc["stop"]
    target = doc["target"]
    lo = min(stop, min(f["p5"] for f in fan)) * 0.99
    hi = max(target, max(f["p95"] for f in fan)) * 1.01
    if hi <= lo:
        hi = lo + 1.0

    def row_of(px):
        frac = (px - lo) / (hi - lo)
        return max(0, min(height - 1, height - 1 - int(round(frac * (height - 1)))))

    grid = [[" " for _ in range(len(fan))] for _ in range(height)]
    r_stop = row_of(stop)
    r_targ = row_of(target)
    r_entry = row_of(entry)
    for col in range(len(fan)):
        grid[r_targ][col] = "-"
        grid[r_stop][col] = "-"
        grid[r_entry][col] = "."
        f = fan[col]
        rp5, rp95, rmed = row_of(f["p5"]), row_of(f["p95"]), row_of(f["median"])
        for rr in range(min(rp95, rp5), max(rp95, rp5) + 1):
            grid[rr][col] = "|"
        grid[rmed][col] = "*"

    lines = ["%s Swing Fan Chart (%d days: * median, | 5th-95th pct, - stop/target):" % (
        doc["symbol"], doc["horizon"])]
    for r in range(height):
        px = hi - (hi - lo) * (r / float(height - 1))
        tag = ""
        if r == r_targ:
            tag = " T=$%.2f" % target
        elif r == r_entry:
            tag = " E=$%.2f" % entry
        elif r == r_stop:
            tag = " S=$%.2f" % stop
        lines.append("%8.2f | %s |%s" % (px, "".join(grid[r]), tag))
    lines.append("         +" + "-" * len(fan) + "+ Day 0 -> %d" % doc["horizon"])
    return "\n".join(lines)


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def _load_plan(path):
    if path and os.path.isfile(path):
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    return None


def cmd_run(a):
    now = parse_now(a.now)
    plan = _load_plan(a.plan) if not (a.symbol and a.entry and a.stop and a.target) else None
    symbol = (a.symbol or (plan or {}).get("symbol") or "").upper()
    entry = a.entry if a.entry is not None else (plan or {}).get("entry")
    stop = a.stop if a.stop is not None else (plan or {}).get("stop")
    target = a.target if a.target is not None else (plan or {}).get("target")
    horizon = a.horizon or (plan or {}).get("max_hold_days") or 15
    setup = a.setup or (plan or {}).get("setup") or "breakout_20d"

    if not symbol or entry is None or stop is None or target is None:
        raise TimeMachineError("pass --symbol --entry --stop --target, or run swing-exit --write first")

    bars = load_daily_bars(symbol, now, offline=a.offline)
    pool = build_pool(bars)
    mc = run_monte_carlo(pool, float(entry), float(stop), float(target),
                         horizon=int(horizon), replays=a.replays, seed=a.seed)
    stop_pct = (float(entry) - float(stop)) / float(entry)
    target_r = (float(target) - float(entry)) / (float(entry) - float(stop))
    hist = historical_replay(bars, setup=setup, stop_pct=stop_pct, target_r=target_r, horizon=int(horizon))

    doc = {
        "symbol": symbol,
        "entry": round(float(entry), 2),
        "stop": round(float(stop), 2),
        "target": round(float(target), 2),
        "bars_used": len(bars),
        "pool_transitions": len(pool),
        "history_from": bars[0]["date"],
        "history_to": bars[-1]["date"],
        "monte_carlo": {k: v for k, v in mc.items() if k != "fan"},
        "historical": hist,
        "fan": mc["fan"],
        "horizon": mc["horizon"],
    }
    if a.write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(doc, indent=2))
        return 0

    print("Swing Time Machine: %s (%d daily bars %s..%s, horizon %d trading days)" % (
        symbol, len(bars), bars[0]["date"], bars[-1]["date"], mc["horizon"]))
    print("  Plan: entry $%.2f, stop $%.2f, target $%.2f (%.2fR)" % (
        doc["entry"], doc["stop"], doc["target"], target_r))
    print("  Monte Carlo (%d replays, seed %d, overnight gaps modeled):" % (mc["replays"], mc["seed"]))
    print("    Target first:  %5.1f%%" % mc["target_pct"])
    print("    Stop first:    %5.1f%%  (gap-through-stop: %.1f%%, avg stop %.2fR)" % (
        mc["stop_pct"], mc["gap_stop_pct"], mc["avg_stop_r"]))
    print("    Time-stop:     %5.1f%%  (median end $%.2f, 5th-95th $%.2f-$%.2f)" % (
        mc["time_stop_pct"], mc["median_close"], mc["p5"], mc["p95"]))
    print("    Expectancy:    %+.2fR" % mc["avg_r"])
    print("  Historical %s (%s..%s): %d trades -> %d target, %d stop (%d gap-stops), %d time-stop, avg %+.2fR" % (
        hist["setup"], bars[0]["date"], bars[-1]["date"], hist["trades"],
        hist["targets"], hist["stops"], hist["gap_stops"], hist["time_stops"], hist["avg_r"]))
    print("  Verdict: " + mc["verdict"])
    if a.write:
        print("Wrote %s. Next: run swing-budget." % a.out)
    return 0


def cmd_chart(a):
    if a.from_file and os.path.isfile(a.from_file):
        with open(a.from_file, encoding="utf-8") as fh:
            doc = json.load(fh)
        print(render_fan_chart(doc))
        return 0
    raise TimeMachineError("run `timemachine.py run --write` first or pass --from FILE")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("run", help="run multi-day Monte Carlo + historical backtest")
    p.add_argument("--symbol")
    p.add_argument("--entry", type=float)
    p.add_argument("--stop", type=float)
    p.add_argument("--target", type=float)
    p.add_argument("--horizon", type=int)
    p.add_argument("--setup")
    p.add_argument("--replays", type=int, default=10000)
    p.add_argument("--seed", type=int, default=19)
    p.add_argument("--plan", default="trader/plan.json")
    p.add_argument("--offline", metavar="PATH")
    p.add_argument("--now")
    p.add_argument("--write", action="store_true", help="write trader/timemachine.json")
    p.add_argument("--out", default="trader/timemachine.json")
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("chart", help="print ASCII fan chart from saved timemachine.json")
    p.add_argument("--from", dest="from_file", default="trader/timemachine.json")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return {"run": cmd_run, "chart": cmd_chart}[a.cmd](a)
    except TimeMachineError as e:
        print("timemachine: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
