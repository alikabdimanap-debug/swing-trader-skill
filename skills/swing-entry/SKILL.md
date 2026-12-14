---
name: swing-entry
description: >-
  Swing Entry Validator for US stocks (long-only). Checks daily (1d) or hourly
  (1h) completed bars for breakout, EMA20/EMA50 pullback, or custom level
  confirmation, enforces chase protection (--max-chase-pct, default 3%), and
  writes trader/entry.json for swing-exit. Use when the user asks "should I
  enter now", "check entry on NVDA", "is it extended", "проверь вход", "точка
  входа", or after swing-scanner / swing-news before swing-exit.
---

# Swing Entry Validator

Run [entry.py](./entry.py) to confirm an entry trigger without chasing extended candles.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-entry/entry.py check NVDA --setup breakout --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-entry/entry.py check AAPL --setup pullback --ma 20 --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-entry/entry.py check TSLA --setup level --level 365.00 --min-vol-ratio 1.2 --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-entry/entry.py watchlist --watchlist trader/watchlist.json
```

## Status Values
- `triggered`: confirmed on completed bar and within `--max-chase-pct` (safe to plan exit)
- `extended`: broke above trigger by more than `--max-chase-pct` (do not chase)
- `waiting`: setup has not confirmed on a completed bar yet

Next step: pass `trader/entry.json` into `swing-exit`.
