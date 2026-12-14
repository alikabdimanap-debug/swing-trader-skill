---
name: swing-timemachine
description: >-
  Multi-day Swing Time Machine (Monte Carlo + historical setup replay). Models
  5 to 20+ trading days on 2-5 years of daily OHLCV bars including overnight
  gaps (gap-through-stop slippage where R < -1.0), and replays the setup on
  past history. Use when the user asks "what are the odds", "simulate this
  swing", "run time machine", "прогони симуляцию", "какие шансы по сделке", or
  after swing-exit before swing-budget.
---

# Swing Time Machine

Run [timemachine.py](./timemachine.py) to test your planned swing trade (`trader/plan.json`) across 10,000 simulated multi-day paths (with overnight gaps) plus historical daily backtests.

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-timemachine/timemachine.py run --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-timemachine/timemachine.py run --symbol NVDA --entry 142.50 --stop 135.00 --target 157.50 --horizon 15 --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-timemachine/timemachine.py chart --from trader/timemachine.json
```

## What It Models
- **Overnight Gaps:** Each simulated day applies `(open / prev_close)` first. If a stock gaps below your stop, the simulated fill is at the gap open (`R <= -1.0`), revealing real gap slippage risk.
- **Conservative Intraday Order:** Checks daily low against stop before daily high against target.
- **Time-Stop:** Trades still open after `--horizon` days close at the simulated closing price.

Next step: size the position with `swing-budget`.
