---
name: swing-analyst
description: >-
  Earnings & Fundamentals Analyst for US swing trading. Pulls quarterly XBRL
  financials (revenue, margins, net income, diluted EPS, YoY growth, TTM) and
  latest 10-Q/10-K/8-K filings from SEC EDGAR, plus estimates the next earnings
  window so you avoid holding swing trades blindly into earnings. Use when the
  user asks "analyze earnings", "check the 10-Q", "when is next earnings",
  "разбери отчётность", "когда отчёт", or before planning a multi-day swing.
---

# Swing Earnings & Fundamentals Analyst

Run [facts.py](./facts.py) to inspect quarterly fundamentals and SEC filings before holding a stock for multiple days.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-analyst/facts.py AAPL
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-analyst/facts.py AAPL NVDA --quarters 8
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-analyst/facts.py AAPL --json
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-analyst/facts.py AAPL MSFT --metrics trader/metrics.json
```

## Notes
- Requires `sec_user_agent` in `trader/config.json` or `SEC_USER_AGENT` env var (`"Your Name you@example.com"`).
- `facts.py` prints an estimated next earnings window (`+90 days` from the latest quarterly filing). Always confirm the exact confirmed earnings date before passing `--earnings YYYY-MM-DD` to `swing-exit`.
- See [metrics.example.json](./metrics.example.json) for the exported metrics schema.
