---
name: swing-news
description: >-
  News Monitor for US swing trading. Tracks breaking Yahoo Finance headlines
  and SEC EDGAR 8-K filings (earnings, deals, executive changes, restatements)
  for your watchlist, planned trade, and open positions. Use when the user asks
  "any news on TSLA", "why is this moving", "check the 8-Ks", "новости по
  акции", "почему растёт/падает", or right after swing-scanner finds setups.
---

# Swing News Monitor

Run [news.py](./news.py) to check fresh headlines and SEC EDGAR 8-K filings for tickers in `trader/watchlist.json`, `trader/plan.json`, and `trader/portfolio.json` (or explicit tickers).

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-news/news.py --tickers TSLA NVDA --hours 72
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-news/news.py                                 # reads watchlist + plan + portfolio
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-news/news.py --tickers AAPL --all --hours 96
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-news/news.py --no-sec                        # Yahoo headlines only
```

## Notes
- SEC EDGAR requests require `sec_user_agent` in `trader/config.json` (or `SEC_USER_AGENT` env var) formatted as `"Your Name you@example.com"`.
- Seen items are tracked in `trader/state/news.json` so you only see new catalysts.
- Flag any earnings/8-K items before entering a multi-day swing trade, and hand off to `swing-analyst` or `swing-entry`.
