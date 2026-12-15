---
name: swing-broker
description: >-
  Swing Paper Broker & Portfolio Simulator for US stocks. Paper trading only by
  default, never submits or executes an order without PASS in trader/risk.json
  AND explicit user "yes". Supports built-in paper_local ($10,000 virtual
  account + trade journal) and direct Alpaca Paper API (which syncs directly
  with TradingView's Trading Panel). Use when the user asks "show ticket",
  "buy it", "paper trade this", "check my paper portfolio", "close position",
  "покажи тикет", "купи на демо", "зафиксируй сделку", or after swing-risk.
---

# Swing Paper Broker

Run [ticket.py](./ticket.py) to inspect tickets, confirm with explicit `yes`, and execute on your local paper portfolio (`paper_local`) or directly via Alpaca Paper API (`alpaca`).

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py show
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py approve --index 0 --reply "yes buy 13 NVDA"
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py execute-local --index 0
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py alpaca-status
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py alpaca-sync
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py protect-alpaca GE --qty 4 --stop 321.90 --target 394.77
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py execute-alpaca --index 0
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py status --prices trader/prices.json
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py close NVDA --price 157.50 --reason target
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-broker/ticket.py log
```

## Two Paper Modes
1. **`paper_local` (default, zero setup):** tracks cash, open positions, portfolio heat, unrealized P&L (`trader/portfolio.json`), and closed trade journal (`trader/trade_journal.json`).
2. **Alpaca Paper + TradingView (direct REST API, no MCP needed):**
   - Put your Paper Trading API keys in `trader/alpaca.env` (`ALPACA_API_KEY`, `ALPACA_SECRET_KEY`, `ALPACA_PAPER_TRADE=true`).
   - Check connection anytime with `ticket.py alpaca-status` and submit approved orders with `ticket.py execute-alpaca --index 0`.
   - In TradingView, open **Trading Panel → Alpaca → Connect** and choose your **Paper Trading** account: bracket orders placed on Alpaca Paper automatically appear on your TradingView charts!
