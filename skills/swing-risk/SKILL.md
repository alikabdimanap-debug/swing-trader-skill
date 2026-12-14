---
name: swing-risk
description: >-
  Swing Risk Manager for US stocks. Checks every GTC bracket order against
  stop-loss, min_reward_risk (2.0R), max_loss_per_trade_usd, max_position_pct,
  cash_buffer_pct, max_open_positions (5), max_portfolio_heat_pct (6%), and
  earnings_buffer_days. Prints PASS or BLOCK and saves trader/risk.json. Use
  when the user asks "check risk", "is this safe to take", "проверь риск",
  "проходит ли по риск-менеджменту", or after swing-budget before swing-broker.
---

# Swing Risk Manager

Run [check.py](./check.py) to validate `trader/orders.json` and record PASS/BLOCK verdicts in `trader/risk.json`.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-risk/check.py
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-risk/check.py --now "2026-10-19 10:15"
```

## Swing Risk Gates
- **Portfolio Heat (`max_portfolio_heat_pct`, default 6.0%):** sums open risk across all held positions in `trader/portfolio.json` plus the new order.
- **Concurrent Positions (`max_open_positions`, default 5):** blocks opening a 6th concurrent position.
- **Earnings Guard (`earnings_buffer_days`, default 2):** blocks if `earnings_date` falls before `exit_by_date` or within 2 trading days (unless `allow_hold_through_earnings: true`).
- **Exits Always Allowed:** closing an existing long position is never blocked by heat, position count, or earnings limits.

Next step: inspect and approve the ticket with `swing-broker`.
