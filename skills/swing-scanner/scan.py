#!/usr/bin/env python3
"""Daily swing chart scanner for swing-scanner. Standard library only.

Scans US-listed common stocks, ordinary shares and ADRs for long-only swing
trading setups on complete daily bars (Yahoo Finance range=1y&interval=1d).

    python3 scan.py universe                         # ~5,900 US stocks -> trader/universe.txt
    python3 scan.py daily                            # scan universe -> trader/watchlist.json
    python3 scan.py daily --symbols TSLA,NVDA,AAPL   # targeted scan
    python3 scan.py daily --setup pullback_ema20     # filter by setup
    python3 scan.py daily --offline DIR              # offline JSON / .json.gz fixtures

Setups (long-only):
  - breakout_20d   : close > 20-day closing high (with EMA50 > EMA200 trend filter)
  - pullback_ema20 : uptrend (close > EMA50 > EMA200), low within 2% of EMA20, bullish close > EMA20
  - pullback_ema50 : close > EMA200, low within 2.5% of EMA50, bullish close > EMA50
  - bull_flag      : prior 10-day run > 10%, tight 5-day range < 6%, close > EMA20
  - vcp_tight      : 5-day range < 50% of 20-day range, close within 5% of 20d high, close > EMA50
  - oversold_bounce: prior Wilder RSI(14) < 30 and close > prior close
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
NASDAQ_URL = "https://www.nasdaqtrader.com/dynamic/SymDir/"
NASDAQ_FILES = ("nasdaqlisted.txt", "otherlisted.txt")
YAHOO_HOSTS = ("https://query2.finance.yahoo.com", "https://query1.finance.yahoo.com")
DEFAULT_UNIVERSE = "trader/universe.txt"
DEFAULT_OUT = "trader/watchlist.json"
DEFAULT_CONFIG = "trader/config.json"

SPARK_MAX = 20
BACKOFF = 2.0
SLEEP = time.sleep
MIN_DAILY_BARS = 35
DIRECT_CHART_LIMIT = 40

SETUPS = [
    ("breakout_20d", "20d breakout"),
    ("pullback_ema20", "EMA20 pullback"),
    ("pullback_ema50", "EMA50 pullback"),
    ("bull_flag", "bull flag"),
    ("vcp_tight", "VCP tight"),
    ("oversold_bounce", "oversold bounce"),
]
LABEL = dict(SETUPS)

NYSE_HOLIDAYS = {
    "2026-01-01": "New Year's Day",
    "2026-01-19": "Martin Luther King, Jr. Day",
    "2026-02-16": "Washington's Birthday",
    "2026-04-03": "Good Friday",
    "2026-05-25": "Memorial Day",
    "2026-06-19": "Juneteenth National Independence Day",
    "2026-07-03": "Independence Day (observed)",
    "2026-09-07": "Labor Day",
    "2026-11-26": "Thanksgiving Day",
    "2026-12-25": "Christmas Day",
    "2027-01-01": "New Year's Day",
    "2027-01-18": "Martin Luther King, Jr. Day",
    "2027-02-15": "Washington's Birthday",
    "2027-03-26": "Good Friday",
    "2027-05-31": "Memorial Day",
    "2027-06-18": "Juneteenth National Independence Day (observed)",
    "2027-07-05": "Independence Day (observed)",
    "2027-09-06": "Labor Day",
    "2027-11-25": "Thanksgiving Day",
    "2027-12-24": "Christmas Day (observed)",
}
NYSE_EARLY_CLOSE = {
    "2026-11-27": "day after Thanksgiving",
    "2026-12-24": "Christmas Eve",
    "2027-11-26": "day after Thanksgiving",
}
OPEN = datetime.time(9, 30)
CLOSE = datetime.time(16, 0)
EARLY = datetime.time(13, 0)
NOTE = ("Daily setups on free delayed Yahoo data; verify liquidity, spreads, and upcoming earnings "
        "before entering. Not financial advice.")


class ScanError(Exception):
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
        raise ScanError('--now wants a time like "2026-10-19 16:05" (New York) or ...Z (UTC)')
    if dt.tzinfo is None:
        return eastern_to_utc(dt)
    return (dt - dt.utcoffset()).replace(tzinfo=None)


def trading_day(d):
    if d.weekday() >= 5:
        return False, "weekend"
    name = NYSE_HOLIDAYS.get(d.isoformat())
    if name:
        return False, "NYSE holiday: " + name
    return True, ""


def session(d):
    ok, _ = trading_day(d)
    if not ok:
        return None
    return OPEN, (EARLY if d.isoformat() in NYSE_EARLY_CLOSE else CLOSE)


# ---------------------------------------------------------------- network

def _ssl_context():
    ca = ssl.get_default_verify_paths().cafile
    if not ca and os.path.isfile("/etc/ssl/cert.pem"):
        return ssl.create_default_context(cafile="/etc/ssl/cert.pem")
    return ssl.create_default_context()


def http_get(url, timeout=20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout, context=_ssl_context()) as r:
        return r.read().decode("utf-8", "replace")


def yahoo_get(path):
    last = "no answer"
    for attempt in (0, 1):
        saw_429 = False
        for host in YAHOO_HOSTS:
            try:
                return http_get(host + path)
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
                raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))
            except (urllib.error.URLError, OSError) as e:
                last = str(getattr(e, "reason", e))
                continue
        if attempt == 0 and saw_429:
            SLEEP(BACKOFF)
            continue
        break
    raise ScanError("Yahoo answered %s for %s" % (last, path.split("?")[0]))


def to_yahoo(sym):
    return sym.upper().replace(".", "-")


def spark_path(symbols, rng, interval):
    return "/v7/finance/spark?symbols=%s&range=%s&interval=%s" % (
        ",".join(to_yahoo(s) for s in symbols), rng, interval)


def chart_path(sym, rng, interval):
    return "/v8/finance/chart/%s?range=%s&interval=%s" % (to_yahoo(sym), rng, interval)


# ---------------------------------------------------------------- parsing

def series_from_result(res):
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0] or {}
    t = res.get("timestamp") or []
    n = len(t)

    def col(k):
        v = q.get(k)
        return list(v) + [None] * (n - len(v)) if isinstance(v, list) else None
    return {"t": list(t), "c": col("close") or [None] * n, "o": col("open"),
            "h": col("high"), "l": col("low"), "v": col("volume"),
            "meta": res.get("meta") or {}}


def parse_spark(text_or_doc, wanted=None):
    doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
    sp = (doc or {}).get("spark") if isinstance(doc, dict) else None
    if not isinstance(sp, dict):
        raise ScanError("Yahoo's spark answer is not the shape this tool knows")
    err = sp.get("error")
    out = {}
    for item in sp.get("result") or []:
        resp = item.get("response") or []
        if not resp:
            continue
        ysym = item.get("symbol") or (resp[0].get("meta") or {}).get("symbol") or ""
        sym = (wanted or {}).get(ysym.upper(), ysym.upper().replace("-", "."))
        out[sym] = series_from_result(resp[0])
    if err and not out:
        raise ScanError("Yahoo spark: %s" % (err.get("description") or err.get("code") or err))
    return out


def parse_chart(text_or_doc, sym=""):
    try:
        doc = json.loads(text_or_doc) if isinstance(text_or_doc, str) else text_or_doc
        chart = doc["chart"]
    except (ValueError, KeyError, TypeError):
        raise ScanError("Yahoo returned something unexpected for %s" % sym)
    res = chart.get("result")
    if not res:
        err = chart.get("error") or {}
        raise ScanError("no data for %s: %s" % (sym, err.get("description", "unknown ticker")))
    return series_from_result(res[0])


def _read_maybe_gz(path):
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as fh:
            return fh.read()
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _stem(name):
    for ext in (".json.gz", ".json"):
        if name.endswith(ext):
            return name[:-len(ext)]
    return name


def _absorb(doc, name_hint, data, errors):
    if isinstance(doc, dict) and "spark" in doc:
        data.update(parse_spark(doc))
    elif isinstance(doc, dict) and "chart" in doc:
        sym = name_hint
        if not sym:
            try:
                sym = (doc["chart"].get("result") or [{}])[0]["meta"]["symbol"]
            except (AttributeError, KeyError, TypeError, IndexError):
                raise ScanError("an offline v8 chart without a symbol: name the file <TICKER>.json")
        sym = sym.upper().replace("-", ".")
        try:
            data[sym] = parse_chart(doc, sym)
        except ScanError as e:
            errors[sym] = str(e)
    elif isinstance(doc, dict):
        for k, v in doc.items():
            _absorb(v, k, data, errors)
    else:
        raise ScanError("offline file %s is not a spark answer, a v8 chart or a bundle" % name_hint)


def load_offline(path):
    data, errors = {}, {}
    if os.path.isdir(path):
        names = sorted(f for f in os.listdir(path) if f.endswith((".json", ".json.gz")))
        if not names:
            raise ScanError("no .json files in %s" % path)
        for f in names:
            try:
                doc = json.loads(_read_maybe_gz(os.path.join(path, f)))
            except ValueError as e:
                raise ScanError("%s is not valid JSON: %s" % (f, e))
            if isinstance(doc, dict) and ("chart" in doc or "spark" in doc):
                _absorb(doc, "" if "spark" in doc else _stem(f), data, errors)
            else:
                _absorb(doc, "", data, errors)
    elif os.path.isfile(path):
        try:
            doc = json.loads(_read_maybe_gz(path))
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        _absorb(doc, "", data, errors)
    else:
        raise ScanError("no offline file or folder at %s" % path)
    return data, errors


# ---------------------------------------------------------------- universe

TICKER = re.compile(r"^[A-Z]{1,5}$|^[A-Z]{1,4}\.[A-Z]$")
ALWAYS_OUT = [
    ("warrant", re.compile(r"\bwarrants?\b")),
    ("unit or right", re.compile(r"\b(units?|rights?),? (each|that|entitling)\b|(?<!the )\brights? to\b")),
    ("note", re.compile(r"\b(notes?|etns?|debentures?)\b")),
    ("coupon", re.compile(r"%")),
    ("depositary", re.compile(r"(?<!american )(?<!global )\bdepositary shares?\b")),
]
COMMON = re.compile(
    r"\bcommon (stock|shares?|units?)\b|\bord(inary)? shares?\b|\bshares? of beneficial interest\b"
    r"|\b(american|global) deposit[ao]ry\b|\bads[s]?\b|\badrs?\b"
    r"|\b(limited partnership|partnership|trust) units?\b|\bl\.?p\.? units?\b"
    r"|\bunits? (of|representing)\b.*\b(limited partner|partnership|beneficial interest|limited liability)")
SOFT_OUT = [
    ("unit", re.compile(r"\bunits?\b")),
    ("right", re.compile(r"\brights?\b")),
    ("bond", re.compile(r"\bbonds?\b")),
    ("preferred", re.compile(r"\bpreferred\b|\bpreference\b")),
]


def classify(row):
    sym = (row.get("Symbol") or row.get("ACT Symbol") or "").strip()
    name = (row.get("Security Name") or "").strip()
    if not sym or not name or row.get("Test Issue") == "Y":
        return "test or blank"
    if row.get("ETF") == "Y" or row.get("NextShares") == "Y":
        return "ETF"
    if not TICKER.match(sym):
        return "suffix ticker"
    lo = name.lower()
    for why, pat in ALWAYS_OUT:
        if pat.search(lo):
            return why
    if COMMON.search(lo):
        return "keep"
    for why, pat in SOFT_OUT:
        if pat.search(lo):
            return why
    if re.search(r"\b(etf|etn|fund)\b", lo):
        return "fund"
    return "keep"


def parse_symdir(text):
    lines = [ln for ln in text.splitlines() if ln.strip()]
    created = None
    if lines and lines[-1].startswith("File Creation Time:"):
        created = lines.pop().split(":", 1)[1].strip()
    if not lines or "|" not in lines[0]:
        raise ScanError("not a Nasdaq Trader symbol directory file")
    hdr = [h.strip() for h in lines[0].split("|")]
    rows = []
    for ln in lines[1:]:
        parts = ln.split("|")
        if len(parts) == len(hdr):
            rows.append(dict(zip(hdr, parts)))
    return rows, created


def build_universe(texts):
    kept, counts, created = {}, {}, None
    for fname in NASDAQ_FILES:
        if fname not in texts:
            raise ScanError("missing %s" % fname)
        rows, c = parse_symdir(texts[fname])
        created = created or c
        counts["rows"] = counts.get("rows", 0) + len(rows)
        for r in rows:
            why = classify(r)
            counts[why] = counts.get(why, 0) + 1
            if why == "keep":
                sym = (r.get("Symbol") or r.get("ACT Symbol")).strip()
                kept[sym] = " ".join((r.get("Security Name") or "").split())
    return sorted(kept.items()), counts, created


# ---------------------------------------------------------------- indicators & setups

def ema_series(values, period):
    """Exponential moving average over values (oldest first). Returns list same length."""
    if not values or period <= 0:
        return []
    k = 2.0 / (period + 1)
    out = [float(values[0])]
    for v in values[1:]:
        out.append(float(v) * k + out[-1] * (1.0 - k))
    return out


def ema(values, period):
    if len(values) < period:
        return None
    seed = sum(values[:period]) / float(period)
    k = 2.0 / (period + 1)
    val = seed
    for v in values[period:]:
        val = float(v) * k + val * (1.0 - k)
    return val


def rsi(closes, n=14):
    if len(closes) < n + 1:
        return None
    g = [max(0.0, closes[i] - closes[i - 1]) for i in range(1, len(closes))]
    lo = [max(0.0, closes[i - 1] - closes[i]) for i in range(1, len(closes))]
    ag, al = sum(g[:n]) / n, sum(lo[:n]) / n
    for i in range(n, len(g)):
        ag = (ag * (n - 1) + g[i]) / n
        al = (al * (n - 1) + lo[i]) / n
    return 100 - 100 / (1 + ag / al) if al else 100.0


def atr14(highs, lows, closes, n=14):
    if len(closes) < n + 1:
        return None
    trs = []
    for i in range(1, len(closes)):
        hi = highs[i] if highs[i] is not None else closes[i]
        lo = lows[i] if lows[i] is not None else closes[i]
        pc = closes[i - 1]
        trs.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    if len(trs) < n:
        return None
    val = sum(trs[:n]) / float(n)
    for tr in trs[n:]:
        val = (val * (n - 1) + tr) / float(n)
    return val


def daily_bars(series, now_utc):
    """Sorted list of complete daily OHLCV dicts before live unclosed today bar."""
    now = to_eastern(now_utc)
    today = now.date()
    s = session(today)
    today_done = s is None or now.time() >= s[1]
    opens = series.get("o") or []
    highs = series.get("h") or []
    lows = series.get("l") or []
    vols = series.get("v") or []
    out = {}
    for i, (ts, c) in enumerate(zip(series.get("t") or [], series.get("c") or [])):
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
        out[d] = {"date": d, "open": o, "high": h, "low": l, "close": cf, "volume": v}
    return [out[d] for d in sorted(out)]


def has_ohlc(series):
    h = series.get("h") or []
    l = series.get("l") or []
    return any(x is not None for x in h) and any(x is not None for x in l)


def stage1_candidate(bars, trend_filter=True):
    """Fast close-only prefilter for spark responses."""
    if len(bars) < MIN_DAILY_BARS:
        return False
    closes = [b["close"] for b in bars]
    last = closes[-1]
    hi20 = max(closes[-21:-1])
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)
    r_prev = rsi(closes[:-1])
    if r_prev is not None and r_prev < 30 and last > closes[-2]:
        return True
    if last > hi20:
        return True
    if (closes[-6] / closes[-16] - 1) > 0.10:
        return True
    if e20 and abs(last - e20) / e20 <= 0.05:
        return True
    if e50 and abs(last - e50) / e50 <= 0.05:
        return True
    if not trend_filter or (e50 and (e200 is None or e50 > e200)):
        if (hi20 - last) / hi20 <= 0.07:
            return True
    return False


def find_setups(bars, trend_filter=True):
    """Evaluate 6 long-only swing setups on complete daily OHLCV bars."""
    closes = [b["close"] for b in bars]
    opens = [b["open"] for b in bars]
    highs = [b["high"] for b in bars]
    lows = [b["low"] for b in bars]
    vols = [b["volume"] for b in bars if b["volume"] is not None]

    last = closes[-1]
    prev_close = closes[-2]
    hi20 = max(closes[-21:-1])
    e20 = ema(closes, 20)
    e50 = ema(closes, 50)
    e200 = ema(closes, 200)
    r = rsi(closes, 14)
    r_prev = rsi(closes[:-1], 14)
    atr = atr14(highs, lows, closes, 14)
    swing_low10 = min(lows[-10:])

    avg_vol20 = (sum(vols[-21:-1]) / float(len(vols[-21:-1]))) if len(vols) >= 21 else (
        sum(vols) / float(len(vols)) if vols else None)
    last_vol = bars[-1]["volume"]
    vol_ratio = (last_vol / avg_vol20) if (last_vol is not None and avg_vol20 and avg_vol20 > 0) else None

    uptrend_full = (e50 is not None and last > e50) and (e200 is None or e50 > e200)
    above_ema200 = (e200 is None or last > e200)

    tags = []
    # 1. 20d breakout
    if last > hi20 and (not trend_filter or uptrend_full):
        tags.append("breakout_20d")

    # 2. Pullback to EMA20
    if e20 is not None and (not trend_filter or uptrend_full):
        touched_ema20 = any(abs(lo - e20) / e20 <= 0.02 for lo in lows[-3:])
        if touched_ema20 and last > e20 and (last > opens[-1] or last > prev_close):
            tags.append("pullback_ema20")

    # 3. Pullback to EMA50
    if e50 is not None and (not trend_filter or above_ema200):
        touched_ema50 = any(abs(lo - e50) / e50 <= 0.025 for lo in lows[-3:])
        if touched_ema50 and last > e50 and last > prev_close:
            tags.append("pullback_ema50")

    # 4. Bull flag
    run = closes[-6] / closes[-16] - 1.0
    rng5 = (max(highs[-5:]) - min(lows[-5:])) / last
    if run > 0.10 and rng5 < 0.06 and (e20 is None or last > e20):
        tags.append("bull_flag")

    # 5. VCP / tight consolidation
    rng20 = (max(highs[-20:]) - min(lows[-20:])) / last
    if rng20 > 0 and rng5 < 0.50 * rng20 and last >= hi20 * 0.95 and (not trend_filter or (e50 is None or last > e50)):
        tags.append("vcp_tight")

    # 6. Oversold bounce (allowed below EMA50)
    if r_prev is not None and r_prev < 30.0 and last > prev_close:
        tags.append("oversold_bounce")

    short_hold = bool(tags) and all(t in ("pullback_ema20", "pullback_ema50", "oversold_bounce") for t in tags)
    suggested_hold = 7 if short_hold else 15

    return tags, {
        "rsi": r,
        "ema20": e20,
        "ema50": e50,
        "ema200": e200,
        "atr14": atr,
        "high20": hi20,
        "swing_low10": swing_low10,
        "avg_vol20": avg_vol20,
        "vol_ratio": vol_ratio,
        "suggested_hold_days": suggested_hold,
    }


def scan_daily(data, symbols, now_utc, min_price=5.0, min_volume=500000,
               trend_filter=True, wanted_setups=None):
    hits, dates = [], {}
    counts = {"requested": len(symbols), "fetched": 0, "illiquid": 0, "short": 0, "scanned": 0}
    for sym in symbols:
        s = data.get(sym)
        if not s:
            continue
        counts["fetched"] += 1
        bars = daily_bars(s, now_utc)
        meta = s.get("meta") or {}
        price = meta.get("regularMarketPrice")
        if price is None and bars:
            price = bars[-1]["close"]
        vol = meta.get("regularMarketVolume")
        if vol is None and bars and bars[-1]["volume"] is not None:
            vol = bars[-1]["volume"]
        if len(bars) < MIN_DAILY_BARS:
            counts["short"] += 1
            continue
        vols = [b["volume"] for b in bars if b["volume"] is not None]
        avg_v = (sum(vols[-20:]) / float(len(vols[-20:]))) if vols else vol
        eff_vol = avg_v if avg_v is not None else vol
        if price is None or price < min_price or (min_volume > 0 and (eff_vol is None or eff_vol < min_volume)):
            counts["illiquid"] += 1
            continue
        counts["scanned"] += 1
        d_last = bars[-1]["date"]
        dates[d_last] = dates.get(d_last, 0) + 1
        tags, nums = find_setups(bars, trend_filter=trend_filter)
        if wanted_setups:
            tags = [t for t in tags if t in wanted_setups]
        if tags:
            hits.append({
                "symbol": sym,
                "setups": tags,
                "price": round(bars[-1]["close"], 2),
                "close_date": d_last.isoformat(),
                "rsi": round(nums["rsi"], 1) if nums["rsi"] is not None else None,
                "ema20": round(nums["ema20"], 2) if nums["ema20"] is not None else None,
                "ema50": round(nums["ema50"], 2) if nums["ema50"] is not None else None,
                "ema200": round(nums["ema200"], 2) if nums["ema200"] is not None else None,
                "atr14": round(nums["atr14"], 2) if nums["atr14"] is not None else None,
                "high20": round(nums["high20"], 2),
                "swing_low10": round(nums["swing_low10"], 2),
                "vol_ratio": round(nums["vol_ratio"], 2) if nums["vol_ratio"] is not None else None,
                "volume": int(eff_vol) if eff_vol is not None else None,
                "suggested_hold_days": nums["suggested_hold_days"],
            })
    hits.sort(key=lambda h: (-(h["price"] * (h["volume"] or 0)), h["symbol"]))
    last_date = max(dates, key=lambda d: (dates[d], d)) if dates else None
    counts["hits"] = len(hits)
    return hits, counts, last_date


# ---------------------------------------------------------------- fetching

def progress(a, msg):
    if not getattr(a, "json", False) and not getattr(a, "quiet", False):
        print(msg, file=sys.stderr)


def fetch_spark(symbols, rng, interval, pause, a=None):
    data, failed = {}, {}
    batches = [symbols[i:i + SPARK_MAX] for i in range(0, len(symbols), SPARK_MAX)]
    for k, batch in enumerate(batches):
        if k and pause:
            SLEEP(pause)
        wanted = {to_yahoo(s): s for s in batch}
        try:
            got = parse_spark(yahoo_get(spark_path(batch, rng, interval)), wanted)
        except (ScanError, ValueError) as e:
            for s in batch:
                failed[s] = str(e)
            continue
        for s in batch:
            if s in got:
                data[s] = got[s]
            else:
                failed[s] = "no data from Yahoo"
        if a is not None and len(batches) > 25 and (k + 1) % 50 == 0:
            progress(a, "  spark %d of %d requests" % (k + 1, len(batches)))
    return data, failed


def fetch_charts(symbols, rng, interval, pause, a=None):
    data, failed = {}, {}
    for k, sym in enumerate(symbols):
        if k and pause:
            SLEEP(pause)
        try:
            data[sym] = parse_chart(yahoo_get(chart_path(sym, rng, interval)), sym)
        except ScanError as e:
            failed[sym] = str(e)
        if a is not None and len(symbols) > 50 and (k + 1) % 50 == 0:
            progress(a, "  chart %d of %d symbols" % (k + 1, len(symbols)))
    return data, failed


def read_symbols(a, offline_syms=None):
    if a.symbols:
        syms = [s for s in re.split(r"[,\s]+", a.symbols.upper()) if s]
    elif a.watchlist:
        syms = symbols_from_file(a.watchlist)
    elif offline_syms is not None and not a.universe:
        syms = sorted(offline_syms)
    else:
        path = a.universe or DEFAULT_UNIVERSE
        if not os.path.exists(path):
            raise ScanError("no %s yet: run `scan.py universe` first, or pass --symbols" % path)
        syms = symbols_from_file(path)
    out = []
    for s in syms:
        if s not in out:
            out.append(s)
    if a.limit:
        out = out[:a.limit]
    if not out:
        raise ScanError("no symbols to scan")
    return out


def symbols_from_file(path):
    if not os.path.exists(path):
        raise ScanError("no file at %s" % path)
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    if text.lstrip().startswith(("{", "[")):
        try:
            doc = json.loads(text)
        except ValueError as e:
            raise ScanError("%s is not valid JSON: %s" % (path, e))
        items = doc.get("hits", []) if isinstance(doc, dict) else doc
        return [str(x.get("symbol") if isinstance(x, dict) else x).upper() for x in items if x]
    out = []
    for ln in text.splitlines():
        ln = ln.strip()
        if ln and not ln.startswith("#"):
            out.append(ln.split("|")[0].strip().upper())
    return out


def write_json(path, doc):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, indent=2)
        fh.write("\n")


def money(x):
    return "${:,.2f}".format(x)


def _n(x):
    x = float(x)
    return str(int(x)) if x == int(x) else "%.2f" % x


# ---------------------------------------------------------------- commands

def cmd_universe(a):
    t0 = time.time()
    texts = {}
    for k, fname in enumerate(NASDAQ_FILES):
        if a.offline:
            p = os.path.join(a.offline, fname)
            if not os.path.exists(p):
                raise ScanError("no %s in %s" % (fname, a.offline))
            with open(p, encoding="utf-8", errors="replace") as fh:
                texts[fname] = fh.read()
        else:
            if k and a.pause:
                SLEEP(a.pause)
            try:
                texts[fname] = http_get(NASDAQ_URL + fname, timeout=60)
            except urllib.error.HTTPError as e:
                raise ScanError("nasdaqtrader.com answered HTTP %d for %s" % (e.code, fname))
            except (urllib.error.URLError, OSError) as e:
                raise ScanError("could not reach nasdaqtrader.com: %s" % getattr(e, "reason", e))
    kept, counts, created = build_universe(texts)
    if not a.no_write:
        d = os.path.dirname(a.out)
        if d:
            os.makedirs(d, exist_ok=True)
        with open(a.out, "w", encoding="utf-8") as fh:
            for sym, name in kept:
                fh.write("%s|%s\n" % (sym, name))
    dropped = {k: v for k, v in counts.items() if k not in ("keep", "rows")}
    if a.json:
        print(json.dumps({"count": len(kept), "rows": counts.get("rows", 0), "files_created": created,
                          "dropped": dropped, "out": None if a.no_write else a.out,
                          "seconds": round(time.time() - t0, 1)}, indent=2))
    else:
        print("Nasdaq Trader symbol directories%s: %s rows." % (
            (", files of %s ET" % created) if created else "", "{:,}".format(counts.get("rows", 0))))
        print("Kept %s US-listed common stocks, ordinary shares and ADRs." % "{:,}".format(len(kept)))
        print("Dropped: " + ", ".join("%s %s" % ("{:,}".format(v), k)
                                      for k, v in sorted(dropped.items(), key=lambda kv: -kv[1])) + ".")
        if not a.no_write:
            print("Wrote %s (one SYMBOL|Name a line)." % a.out)
    return 0 if kept else 1


def cmd_daily(a):
    t0 = time.time()
    now = parse_now(a.now)
    offline_syms = None
    if a.offline:
        data, failed = load_offline(a.offline)
        offline_syms = sorted(set(data) | set(failed))
    symbols = read_symbols(a, offline_syms)
    trend_filter = not a.no_trend_filter
    wanted_setups = set(s.strip() for s in a.setup.split(",") if s.strip()) if a.setup else None
    if wanted_setups:
        unknown = wanted_setups - set(LABEL)
        if unknown:
            raise ScanError("unknown setup(s): %s (choose from %s)" % (", ".join(sorted(unknown)), ", ".join(LABEL)))

    if not a.offline:
        if len(symbols) <= DIRECT_CHART_LIMIT:
            progress(a, "Fetching 1y daily OHLCV for %d symbol(s)..." % len(symbols))
            data, failed = fetch_charts(symbols, "1y", "1d", a.pause, a)
        else:
            progress(a, "Stage 1: fetching 1y daily closes for %s symbols (%d spark requests)..."
                     % ("{:,}".format(len(symbols)), (len(symbols) + SPARK_MAX - 1) // SPARK_MAX))
            stage1, failed = fetch_spark(symbols, "1y", "1d", a.pause, a)
            cands = []
            for sym in symbols:
                s = stage1.get(sym)
                if not s:
                    continue
                bars = daily_bars(s, now)
                meta = s.get("meta") or {}
                p = meta.get("regularMarketPrice") or (bars[-1]["close"] if bars else None)
                v = meta.get("regularMarketVolume")
                if p is None or p < a.min_price or (a.min_volume > 0 and (v is None or v < a.min_volume)):
                    continue
                if stage1_candidate(bars, trend_filter=trend_filter):
                    cands.append(sym)
            progress(a, "Stage 2: fetching full OHLCV for %d candidate(s)..." % len(cands))
            data, f2 = fetch_charts(cands, "1y", "1d", a.pause, a)
            failed.update(f2)

    hits, counts, last_date = scan_daily(
        data, symbols, now, a.min_price, a.min_volume,
        trend_filter=trend_filter, wanted_setups=wanted_setups)
    nfailed = len(symbols) - counts["fetched"]
    as_of = ("%s close" % last_date.isoformat()) if last_date else None
    doc = {
        "created_by": "swing-scanner",
        "created_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "mode": "daily",
        "as_of": as_of,
        "universe": len(symbols),
        "scanned": counts["scanned"],
        "failed": nfailed,
        "source": "yahoo",
        "filters": {"min_price": a.min_price, "min_volume": a.min_volume, "trend_filter": trend_filter},
        "note": NOTE,
        "hits": hits,
    }
    if a.offline:
        doc["offline"] = os.path.basename(a.offline.rstrip("/"))
    if not a.no_write:
        write_json(a.out, doc)
    if a.json:
        print(json.dumps(dict(doc, counts=counts, seconds=round(time.time() - t0, 1)), indent=2))
        return 0 if hits else 1

    local = to_eastern(now)
    print("Swing daily scan, %s ET, closes through %s." % (
        local.strftime("%a %Y-%m-%d %H:%M"), last_date.isoformat() if last_date else "nothing"))
    print("Fetched %s of %s charts%s. %s passed liquidity ($%s+ and %s+ avg vol); %s scanned." % (
        "{:,}".format(counts["fetched"]), "{:,}".format(len(symbols)),
        (" (%s failed)" % "{:,}".format(nfailed)) if nfailed else "",
        "{:,}".format(counts["fetched"] - counts["illiquid"]), _n(a.min_price),
        "{:,}".format(a.min_volume), "{:,}".format(counts["scanned"])))
    if hits:
        per = [(k, sum(1 for h in hits if k in h["setups"])) for k, _ in SETUPS]
        print("%d chart%s matched: %s." % (len(hits), "" if len(hits) == 1 else "s",
                                          ", ".join("%d %s" % (n, LABEL[k]) for k, n in per if n)))
        print("Most liquid first (price x volume):")
    else:
        print("No swing setups matched.")
    for h in hits[:a.show]:
        vr = (" vol %.1fx" % h["vol_ratio"]) if h.get("vol_ratio") is not None else ""
        print("  %-6s %9s  RSI %4s  ATR %5s%s  hold ~%dd  %s" % (
            h["symbol"], money(h["price"]),
            ("%.1f" % h["rsi"]) if h["rsi"] is not None else "-",
            ("$%.2f" % h["atr14"]) if h["atr14"] is not None else "-",
            vr, h["suggested_hold_days"],
            ", ".join(LABEL[t] for t in h["setups"])))
    if len(hits) > a.show:
        print("  ... and %d more in %s (--show N for more)." % (len(hits) - a.show, a.out))
    if not a.no_write:
        print("Wrote %s (%d hit%s)." % (a.out, len(hits), "" if len(hits) == 1 else "s"))
    print(NOTE + " Next: check swing-news / swing-analyst, then swing-entry.")
    return 0 if hits else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd")

    p = sub.add_parser("universe", help="build US common stock universe from Nasdaq Trader")
    p.add_argument("--out", default=DEFAULT_UNIVERSE)
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--offline", metavar="DIR")
    p.add_argument("--pause", type=float, default=0.3)
    p.add_argument("--json", action="store_true")

    p = sub.add_parser("daily", help="scan daily charts for long swing setups")
    p.add_argument("--symbols", help="comma/space separated tickers")
    p.add_argument("--watchlist", help="read tickers from JSON or text file")
    p.add_argument("--universe", help="path to universe.txt (default %s)" % DEFAULT_UNIVERSE)
    p.add_argument("--setup", help="comma-separated setups: " + ",".join(LABEL))
    p.add_argument("--min-price", type=float, default=5.0)
    p.add_argument("--min-volume", type=int, default=500000)
    p.add_argument("--no-trend-filter", action="store_true", help="allow setups even below EMA50/EMA200")
    p.add_argument("--limit", type=int)
    p.add_argument("--show", type=int, default=25)
    p.add_argument("--pause", type=float, default=0.25)
    p.add_argument("--out", default=DEFAULT_OUT)
    p.add_argument("--no-write", action="store_true")
    p.add_argument("--offline", metavar="PATH")
    p.add_argument("--now", help='New York time like "2026-10-19 16:05" or ISO UTC')
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")

    a = ap.parse_args(argv)
    if not a.cmd:
        ap.print_help()
        return 2
    try:
        return {"universe": cmd_universe, "daily": cmd_daily}[a.cmd](a)
    except ScanError as e:
        print("scan: %s" % e, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
