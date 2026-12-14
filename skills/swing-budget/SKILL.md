---
name: swing-budget
description: >-
  Swing Position Sizer for US stocks. Reads trader/plan.json, trader/config.json,
  and live trader/portfolio.json cash/equity, computes whole shares inside
  max_loss_per_trade_usd, max_position_pct, max_order_usd, and cash buffer, and
  writes a GTC bracket order to trader/orders.json. Use when the user asks "size
  this swing", "how many shares", "рассчитай объём позиции", "на сколько акций
  входить", or after swing-timemachine before swing-risk.
---

# Swing Position Sizer

Run [size.py](./size.py) to size a GTC bracket order from `trader/plan.json` and save `trader/orders.json`. Nothing is sent to any broker.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-budget/size.py --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-budget/size.py --budget 10000 --max-loss 100 --write
```

## Defaults
See [config.example.json](./config.example.json): `$10,000` paper budget, `$100` max loss per trade (1%), `25%` max position size, `10%` cash buffer, `2.0R` minimum reward:risk, `GTC` time-in-force.

Next step: validate all swing & portfolio-heat limits with `swing-risk`.
