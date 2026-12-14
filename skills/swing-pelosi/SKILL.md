---
name: swing-pelosi
description: >-
  Congress Trade Tracker (STOCK Act PTR disclosures). Reads the US House
  Clerk's public Periodic Transaction Reports and flags new stock purchases or
  sales by members of Congress, highlighting tickers on your watchlist or
  portfolio. Use when the user asks "what is Pelosi buying", "Congress trades",
  "сделки конгрессменов", "что покупает Пелоси", or wants politician swing leads.
---

# Swing Congress Trade Tracker

Run [ptr.py](./ptr.py) to inspect public House Periodic Transaction Reports (PTRs).

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-pelosi/ptr.py index --member pelosi
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-pelosi/ptr.py index --year 2026 --since 2026-10-01
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-pelosi/ptr.py new --member pelosi --read
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-pelosi/ptr.py fetch 20035143
```

## Notes
- Reading PTR PDFs via CLI uses `pdftotext` (`brew install poppler`).
- Under the STOCK Act, trades are disclosed up to 45 days after execution and reported in dollar ranges, not exact share prices. Treat disclosures as research leads, never inside information.
