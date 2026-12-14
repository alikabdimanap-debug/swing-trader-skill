---
name: swing-scanner
description: >-
  Daily Swing Chart Scanner for US stocks (long-only). Builds the US common
  stock universe from Nasdaq Trader and scans 1-year daily OHLCV charts for
  swing setups: 20-day breakouts, EMA20/EMA50 pullbacks, bull flags, VCP tight
  consolidations, and oversold bounces with liquidity and trend filters. Use
  when the user asks "scan for swings", "find swing setups", "scan the market",
  "поищи акции для свинга", "найди сетапы", or at the start of a swing scan
  before swing-news and swing-entry.
---

# Swing Daily Chart Scanner

Run [scan.py](./scan.py) to find liquid US stocks (long-only) matching swing setups on complete daily bars, and write `trader/watchlist.json`.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-scanner/scan.py universe
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-scanner/scan.py daily --symbols NVDA,MSFT,AAPL,META,AMD
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-scanner/scan.py daily --setup pullback_ema20 --min-price 10
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-scanner/scan.py daily --limit 300
```

## Setups & Hold Horizon
- `breakout_20d` / `bull_flag` / `vcp_tight` -> suggests ~15 trading days (`suggested_hold_days: 15`)
- `pullback_ema20` / `pullback_ema50` / `oversold_bounce` -> suggests ~7 trading days (`suggested_hold_days: 7`)

Next step: check catalysts and upcoming earnings with `swing-news` / `swing-analyst`, then verify exact entry with `swing-entry`.
