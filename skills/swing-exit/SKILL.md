---
name: swing-exit
description: >-
  Swing Exit Planner for US stocks (long-only). Sets stop-loss (swing-low,
  daily ATR, EMA20/EMA50, percent, or price), take-profit (2R/3R/price),
  trailing rule, max holding horizon (exit_by_date on NYSE calendar), and
  earnings-date guard, writing trader/plan.json. Use when the user asks "set
  swing stop and target", "plan the exit", "сколько держать позицию", "рассчитай
  стоп и тейк", or right after swing-entry before swing-timemachine.
---

# Swing Exit Planner

Run [exit.py](./exit.py) to build a disciplined exit plan with stop, target, and time-stop horizon (`trader/plan.json`).

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-exit/exit.py plan --stop swing-low --target 2R --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-exit/exit.py plan --symbol NVDA --entry 142.50 --stop atr:1.5 --target 3R --max-hold-days 15 --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-exit/exit.py plan --stop ema20 --target 2R --trail ema20 --earnings 2026-11-18 --before-earnings --write
```

## Stop & Holding Rules
- `--stop`: `swing-low` (10-day low minus 0.25×ATR14), `swing-low:N`, `atr:K`, `ema20`, `ema50`, `pct:X`, `price:X`
- `--target`: `2R`, `3R`, `price:X`, `pct:X`
- `--max-hold-days`: defaults to `entry.json`'s `suggested_hold_days` or config's `default_max_hold_days` (15 trading days)
- `--earnings YYYY-MM-DD --before-earnings`: clamps `exit_by_date` to 1 trading day before earnings to avoid binary earnings gap risk.

Next step: run `swing-timemachine` to replay the plan over multi-year daily bars with overnight gaps.
