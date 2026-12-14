---
name: swing-alerts
description: >-
  Swing Price, Trailing-Close, Time-Stop & Earnings Alerts for US stocks. Knows
  NYSE 2026-2027 holidays/early closes, reads trader/plan.json to create stop,
  target, time-stop (on_date), and pre-earnings alerts, plus supports
  close_below alerts for daily EMA trailing stops. Use when the user asks "set
  alerts for my swing", "watch my stop and time-stop", "is NYSE open",
  "поставь алерты", "следи за сделкой", or after swing-broker executes a trade.
---

# Swing Alerts

Run [alerts.py](./alerts.py) to monitor open swing trades (stop, target, daily close below trailing EMA, `exit_by_date` time-stop, and pre-earnings reminders).

## Commands

```bash
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-alerts/alerts.py clock
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-alerts/alerts.py add --from-plan
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-alerts/alerts.py add --symbol NVDA --close-below 138.00 --note "EMA20 trail"
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-alerts/alerts.py quote --holdings --write
python3 ~/.gemini/config/plugins/swing-trader-skill/skills/swing-alerts/alerts.py check
```

## Scheduling
In Antigravity, you can pair `alerts.py check` with `/schedule` (for example, once after the daily close or every hour during market hours). See [alerts.example.json](./alerts.example.json) for rule formats.
