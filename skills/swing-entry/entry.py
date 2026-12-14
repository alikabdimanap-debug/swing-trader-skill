#!/usr/bin/env python3
"""Swing entry validator for swing-entry. Standard library only.

Checks daily (1d, default) or hourly (1h) completed bars for long-only swing
entries with chase protection and optional volume confirmation.

    python3 entry.py check NVDA --setup breakout --write
    python3 entry.py check AAPL --setup pullback --ma 20 --write
    python3 entry.py check TSLA --setup level --level 365.00 --write
    python3 entry.py watchlist --watchlist trader/watchlist.json
"""

import argparse
import datetime
import gzip
import json
import os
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


class EntryError(Exception):
    pass


# ---------------------------------------------------------------- time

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
        raise EntryError('--now wants a time like "2026-10-19 16:05" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def session(d):
    if d.weekday() >= 5 or d.isoformat() in NYSE_HOLIDAYS:
        return None
    return OPEN, (EARLY if d.isoformat() in NYSE_EARLY_CLOSE else CLOSE)


# ---------------------------------------------------------------- data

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
                raise EntryError("Yahoo answered %s" % last)
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise EntryError("Yahoo answered %s" % last)


def read_offline(path, sym):
    if os.path.isdir(path):
        candidates = [
            os.path.join(path, "%s.json" % sym.upper()),
            os.path.join(path, "%s.json.gz" % sym.upper()),
            os.path.join(path, "yahoo-%s.json" % sym.upper()),
        ]
        target = next((p for p in candidates if os.path.isfile(p)), None)
        if not target:
            raise EntryError("no offline chart file for %s in %s" % (sym, path))
    else:
        target = path
    if not os.path.isfile(target):
        raise EntryError("offline file not found: %s" % target)
    if target.endswith(".gz"):
        with gzip.open(target, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(target, encoding="utf-8") as fh:
        return fh.read()


def get_chart(sym, interval="1d", offline=None):
    rng = "6mo" if interval == "1d" else "1mo"
    if offline:
        text = read_offline(offline, sym)
    else:
        text = yahoo_get("/v8/finance/chart/%s?range=%s&interval=%s" % (to_yahoo(sym), rng, interval))
    try:
        doc = json.loads(text)
        res = (doc["chart"].get("result") or [])
    except (ValueError, KeyError, TypeError):
        raise EntryError("Yahoo returned unexpected JSON for %s" % sym)
    if not res:
        err = (doc.get("chart") or {}).get("error") or {}
        raise EntryError("no chart data for %s: %s" % (sym, err.get("description", "unknown")))
    return res[0]


def completed_bars(chart_res, now_utc, interval="1d"):
    """Extract sorted completed OHLCV bars as of now_utc."""
    t_list = chart_res.get("timestamp") or []
    q = ((chart_res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    opens = q.get("open") or []
    highs = q.get("high") or []
    lows = q.get("low") or []
    closes = q.get("close") or []
    vols = q.get("volume") or []

    now_et = to_eastern(now_utc)
    today = now_et.date()
    s = session(today)
    today_done = s is None or now_et.time() >= s[1]

    if interval == "1d":
        out = {}
        for i, ts in enumerate(t_list):
            c = closes[i] if i < len(closes) else None
            if c is None:
                continue
            d = ts_to_eastern(ts).date()
            if d > today or (d == today and not today_done):
                continue
            cf = float(c)
            o = float(opens[i]) if i < len(opens) and opens[i] is not None else cf
            h = float(highs[i]) if i < len(highs) and highs[i] is not None else cf
            l = float(lows[i]) if i < len(lows) and lows[i] is not None else cf
            v = float(vols[i]) if i < len(vols) and vols[i] is not None else None
            out[d] = {"dt": datetime.datetime.combine(d, datetime.time(16, 0)), "date": d.isoformat(),
                      "open": o, "high": h, "low": l, "close": cf, "volume": v}
        return [out[d] for d in sorted(out)]

    # 1h bars: bar timestamp is bar start; completed once bar_start + 1h <= now_et
    out = {}
    for i, ts in enumerate(t_list):
        c = closes[i] if i < len(closes) else None
        if c is None:
            continue
        dt_et = ts_to_eastern(ts)
        if dt_et + datetime.timedelta(hours=1) > now_et:
            continue
        cf = float(c)
        o = float(opens[i]) if i < len(opens) and opens[i] is not None else cf
        h = float(highs[i]) if i < len(highs) and highs[i] is not None else cf
        l = float(lows[i]) if i < len(lows) and lows[i] is not None else cf
        v = float(vols[i]) if i < len(vols) and vols[i] is not None else None
        out[dt_et] = {"dt": dt_et, "date": dt_et.date().isoformat(),
                      "open": o, "high": h, "low": l, "close": cf, "volume": v}
    return [out[k] for k in sorted(out)]


# ---------------------------------------------------------------- indicators & eval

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


def evaluate(chart_res, sym, now_utc, setup="breakout", interval="1d", level=None,
             ma=20, zone_pct=2.0, max_chase_pct=3.0, min_vol_ratio=0.0):
    bars = completed_bars(chart_res, now_utc, interval=interval)
    min_bars = 55 if setup == "pullback" and ma == 50 else 25
    if len(bars) < min_bars:
        raise EntryError("%s has only %d completed %s bars (need at least %d)" % (
            sym, len(bars), interval, min_bars))

    closes = [b["close"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars if b["volume"] is not None]
    last = bars[-1]
    c = last["close"]
    prev_c = bars[-2]["close"]

    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    atr = atr14(bars, 14)
    swing_low10 = min(lows[-10:])

    avg_vol20 = (sum(vols[-21:-1]) / float(len(vols[-21:-1]))) if len(vols) >= 21 else (
        sum(vols) / float(len(vols)) if vols else None)
    vol_ratio = (last["volume"] / avg_vol20) if (last["volume"] is not None and avg_vol20 and avg_vol20 > 0) else None

    if setup == "level":
        if level is None or level <= 0:
            raise EntryError("--setup level requires --level PRICE")
        trigger = float(level)
        cond_ok = c > trigger
        reason_wait = "close $%.2f is still at or below level $%.2f" % (c, trigger)
        suggested_hold = 15
    elif setup == "breakout":
        trigger = float(level) if level else max(closes[-21:-1])
        cond_ok = c > trigger
        reason_wait = "close $%.2f has not closed above 20-bar high $%.2f" % (c, trigger)
        suggested_hold = 15
    elif setup == "pullback":
        if ma not in (20, 50):
            raise EntryError("--ma must be 20 or 50")
        target_ema = e20 if ma == 20 else e50
        if target_ema is None:
            raise EntryError("not enough bars for EMA%d" % ma)
        trigger = target_ema
        trend_ok = True if (interval != "1d" or ma == 50 or e50 is None) else (c > e50)
        touched = any(abs(lo - target_ema) / target_ema <= (zone_pct / 100.0) or lo <= target_ema * (1.0 + zone_pct / 100.0)
                      for lo in lows[-3:])
        cond_ok = trend_ok and touched and c > target_ema and c > prev_c
        if not trend_ok:
            reason_wait = "close $%.2f is below EMA50 $%.2f (uptrend required)" % (c, e50)
        elif not touched:
            reason_wait = "recent low did not pull back within %.1f%% of EMA%d ($%.2f)" % (zone_pct, ma, target_ema)
        elif c <= target_ema:
            reason_wait = "close $%.2f is still below EMA%d $%.2f" % (c, ma, target_ema)
        else:
            reason_wait = "close $%.2f is not above prior close $%.2f yet" % (c, prev_c)
        suggested_hold = 7
    else:
        raise EntryError("unknown setup %r" % setup)

    chase_pct = ((c / trigger) - 1.0) * 100.0 if trigger > 0 else 0.0
    vol_ok = True if min_vol_ratio <= 0 else (vol_ratio is not None and vol_ratio >= min_vol_ratio)

    if not cond_ok:
        status = "waiting"
        note = reason_wait
    elif chase_pct > max_chase_pct:
        status = "extended"
        note = "close $%.2f is %.2f%% above trigger $%.2f (over --max-chase-pct %.1f%%; do not chase)" % (
            c, chase_pct, trigger, max_chase_pct)
    elif not vol_ok:
        status = "waiting"
        vr_str = ("%.2fx" % vol_ratio) if vol_ratio is not None else "n/a"
        note = "price triggered above $%.2f, waiting for volume >= %.2fx (currently %s)" % (
            trigger, min_vol_ratio, vr_str)
    else:
        status = "triggered"
        note = "long %s confirmed at $%.2f (+%.2f%% above trigger $%.2f)" % (setup, c, chase_pct, trigger)

    return {
        "symbol": sym.upper(),
        "side": "buy",
        "setup": setup,
        "interval": interval,
        "status": status,
        "entry_price": round(c, 2),
        "trigger_level": round(trigger, 2),
        "chase_pct": round(chase_pct, 2),
        "entry_date": last["date"],
        "ema20": round(e20, 2) if e20 is not None else None,
        "ema50": round(e50, 2) if e50 is not None else None,
        "atr14": round(atr, 2) if atr is not None else None,
        "swing_low10": round(swing_low10, 2),
        "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
        "suggested_hold_days": suggested_hold,
        "note": note,
    }


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def render(res):
    vr = ("  vol %.2fx" % res["vol_ratio"]) if res.get("vol_ratio") is not None else ""
    atr_s = ("  ATR14 $%.2f" % res["atr14"]) if res.get("atr14") is not None else ""
    lines = [
        "%s [%s] %s (%s, %s): entry $%.2f, trigger $%.2f (%+.2f%%)%s%s" % (
            res["symbol"], res["status"].upper(), res["setup"], res["interval"], res["entry_date"],
            res["entry_price"], res["trigger_level"], res["chase_pct"], atr_s, vr),
        "  " + res["note"],
    ]
    return "\n".join(lines)


def _common_args(p):
    p.add_argument("--setup", default="breakout", choices=["breakout", "pullback", "level"])
    p.add_argument("--interval", default="1d", choices=["1d", "1h"])
    p.add_argument("--level", type=float)
    p.add_argument("--ma", type=int, default=20, choices=[20, 50])
    p.add_argument("--zone-pct", type=float, default=2.0)
    p.add_argument("--max-chase-pct", type=float, default=3.0)
    p.add_argument("--min-vol-ratio", type=float, default=0.0)
    p.add_argument("--offline", metavar="PATH")
    p.add_argument("--now")
    p.add_argument("--json", action="store_true")


def cmd_check(a):
    now = parse_now(a.now)
    chart = get_chart(a.symbol, interval=a.interval, offline=a.offline)
    res = evaluate(chart, a.symbol, now, setup=a.setup, interval=a.interval, level=a.level,
                   ma=a.ma, zone_pct=a.zone_pct, max_chase_pct=a.max_chase_pct,
                   min_vol_ratio=a.min_vol_ratio)
    if a.write:
        write_json(a.out, res)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        print(render(res))
        if a.write:
            print("Wrote %s." % a.out)
    return 0 if res["status"] == "triggered" else 1


def cmd_watchlist(a):
    if not os.path.isfile(a.watchlist):
        raise EntryError("watchlist not found at %s (run swing-scanner first)" % a.watchlist)
    with open(a.watchlist, encoding="utf-8") as fh:
        doc = json.load(fh)
    hits = doc.get("hits", [])
    if not hits:
        raise EntryError("no hits in %s" % a.watchlist)
    now = parse_now(a.now)
    results = []
    for h in hits[:a.limit]:
        sym = h.get("symbol")
        if not sym:
            continue
        setups = h.get("setups") or []
        setup = a.setup
        ma = a.ma
        if not a.force_setup and setups:
            if any(s.startswith("pullback_") for s in setups):
                setup = "pullback"
                ma = 50 if "pullback_ema50" in setups and "pullback_ema20" not in setups else 20
            else:
                setup = "breakout"
        try:
            chart = get_chart(sym, interval=a.interval, offline=a.offline)
            res = evaluate(chart, sym, now, setup=setup, interval=a.interval, level=a.level,
                           ma=ma, zone_pct=a.zone_pct, max_chase_pct=a.max_chase_pct,
                           min_vol_ratio=a.min_vol_ratio)
            results.append(res)
        except EntryError as e:
            results.append({"symbol": sym, "status": "error", "note": str(e)})
    if a.json:
        print(json.dumps({"checked": len(results), "results": results}, indent=2))
    else:
        for r in results:
            if r["status"] == "error":
                print("%s [ERROR] %s" % (r["symbol"], r["note"]))
            else:
                print(render(r))
    return 0 if any(r["status"] == "triggered" for r in results) else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("check", help="validate swing entry on one ticker")
    p.add_argument("symbol")
    _common_args(p)
    p.add_argument("--write", action="store_true", help="write result to trader/entry.json")
    p.add_argument("--out", default="trader/entry.json")

    p = sub.add_parser("watchlist", help="check all tickers in trader/watchlist.json")
    _common_args(p)
    p.add_argument("--watchlist", default="trader/watchlist.json")
    p.add_argument("--limit", type=int, default=20)
    p.add_argument("--force-setup", action="store_true")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return {"check": cmd_check, "watchlist": cmd_watchlist}[a.cmd](a)
    except EntryError as e:
        print("entry: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
