# Swing Trader Skill

Набор из **11 скиллов** для свинг-трейдинга акциями США (**только лонг**, стандартная библиотека Python 3.8+, без `pip install`, без платных API-ключей) в формате нативного плагина **Antigravity**.

Адаптировано под свинг-трейдинг на базе MIT-проекта [day-trader-skill](https://github.com/Jakeschincariol/day-trader-skill) (Jake Schincariol).

---

## Что внутри (11 скиллов)

| Скилл | Роль | Что делает |
| :--- | :--- | :--- |
| `swing-scanner` | Дневной сканер | Собирает список акций США с Nasdaq Trader и ищет свинг-сетапы на дневных свечах: `breakout_20d`, `pullback_ema20`, `pullback_ema50`, `bull_flag`, `vcp_tight`, `oversold_bounce`. |
| `swing-news` | Монитор новостей | Отслеживает новости Yahoo Finance и формы 8-K в SEC EDGAR по твоему вотчлисту и портфелю. |
| `swing-analyst` | Фундаментальный анализ | Читает квартальную отчётность (10-Q/10-K/8-K) из SEC EDGAR (выручка, маржа, EPS, YoY, TTM) и оценивает примерное окно следующего отчёта. |
| `swing-entry` | Валидатор входа | Проверяет подтверждение входа на дневных (`1d`) или часовых (`1h`) свечах с защитой от погони за ценой (`--max-chase-pct`, по умолчанию `3%`). |
| `swing-exit` | Планировщик выхода | Считает стоп (`swing-low`, `atr:K`, `ema20`, `ema50`, `pct:X`, `price:X`), цель (`2R`/`3R`), `max_hold_days` (`exit_by_date` по календарю NYSE) и защиту от переноса через отчёт (`--earnings ... --before-earnings`). |
| `swing-timemachine` | Машина времени | 10 000 Монте-Карло симуляций на 2–5 годах дневных свечей с **учётом ночных гэпов** (честное проскальзывание, если цена открывается ниже стопа) + исторический бэктест сетапа + ASCII-график веера вероятностей. |
| `swing-budget` | Сайзинг позиции | Рассчитывает количество целых акций под депозит, макс. убыток на сделку (`$100`), макс. долю позиции (`25%`), макс. ордер (`$2,500`) и кеш-буфер (`10%`), формируя GTC брекет-ордер. |
| `swing-risk` | Риск-менеджер | Проверяет R:R (`>= 2.0`), стоп, `max_open_positions` (`5`), **Portfolio Heat** (`<= 6%` суммарного риска по всем открытым позициям) и **Earnings Guard** (блок перед отчётом). Выдаёт `PASS` или `BLOCK`. |
| `swing-broker` | Демо-брокер и журнал | Строго `paper: true`. Требует `PASS` от `swing-risk` и явного `yes`. Поддерживает встроенный `paper_local` (демо-портфель `$10,000` + журнал сделок) и **Alpaca Paper** (связка с TradingView). |
| `swing-alerts` | Алерты и тайм-стоп | Стоп, тейк, `close_below` (закрытие дня ниже трейлинг-EMA), `on_date` (напоминание о `exit_by_date` и приближении отчёта). Знает праздники NYSE 2026–2027. |
| `swing-pelosi` | Трекер Конгресса | Читает публичные отчёты (PTR) о сделках членов Палаты представителей США. |

---

## Конвейер работы

```text
swing-scanner -> swing-news / swing-analyst -> swing-entry -> swing-exit
  -> swing-timemachine -> swing-budget -> swing-risk -> swing-broker -> swing-alerts
```

Все промежуточные файлы и состояние виртуального счёта сохраняются в папку `trader/` в текущем рабочем каталоге.

---

## Дефолтные настройки демо-счёта (`skills/swing-budget/config.example.json`)

- **Демо-бюджет:** `$10,000`
- **Макс. риск на сделку:** `$100` (`1%`)
- **Макс. суммарный риск портфеля (Portfolio Heat):** `6.0%` (`$600`)
- **Макс. одновременных позиций:** `5`
- **Макс. размер одной позиции:** `25%` (`$2,500`), **кеш-буфер:** `10%`
- **Мин. Reward:Risk:** `2.0R`
- **Тайм-стоп по умолчанию:** `15` торговых дней (для откатов к EMA / отскоков — `7`)
- **Защита от отчётов:** блок сделок за `2` торговых дня до отчёта или если отчёт попадает внутрь `exit_by_date`
- **Тип ордера:** `gtc` (Good-Til-Canceled)

---

## Демо-брокер: `paper_local` vs Alpaca Paper + TradingView

1. **Встроенный `paper_local` (по умолчанию, без регистраций):**
   Скилл сам ведёт виртуальный счёт `$10,000` в `trader/portfolio.json`, пересчитывает открытый риск (Portfolio Heat), нереализованный P&L и записывает закрытые сделки в `trader/trade_journal.json`.
2. **Alpaca Paper + TradingView:**
   - Создай бесплатный **Paper Trading** аккаунт в Alpaca и выпусти Paper API-ключи.
   - Скопируй [mcp_config.example.json](./mcp_config.example.json) как `mcp_config.json` при установке плагина (с `"ALPACA_PAPER_TRADE": "true"`).
   - В **TradingView** открой внизу панель **Trading Panel → Alpaca → Connect** и выбери свой **Paper** счёт: все ордера со стопами и тейками, отправленные через Alpaca Paper, будут сразу видны прямо на графиках в TradingView.

---

## Быстрый старт (CLI)

```bash
python3 skills/swing-scanner/scan.py universe
python3 skills/swing-scanner/scan.py daily --symbols NVDA,AAPL,MSFT,AMD
python3 skills/swing-news/news.py --tickers NVDA --hours 72
python3 skills/swing-analyst/facts.py NVDA
python3 skills/swing-entry/entry.py check NVDA --setup breakout --write
python3 skills/swing-exit/exit.py plan --stop swing-low --target 2R --write
python3 skills/swing-timemachine/timemachine.py run --write
python3 skills/swing-timemachine/timemachine.py chart --from trader/timemachine.json
python3 skills/swing-budget/size.py --write
python3 skills/swing-risk/check.py
python3 skills/swing-broker/ticket.py show
python3 skills/swing-broker/ticket.py approve --index 0 --reply "yes buy NVDA"
python3 skills/swing-broker/ticket.py execute-local --index 0
python3 skills/swing-alerts/alerts.py add --from-plan
```

---

## Запуск офлайн-тестов

```bash
python3 -m unittest discover -s tests -v
```

---

## Установка в Antigravity как плагин (когда будешь готов)

Репозиторий уже имеет структуру нативного плагина Antigravity (`plugin.json` + `skills/`). Чтобы подключить его глобально, достаточно будет скопировать или прилинковать папку в `~/.gemini/config/plugins/swing-trader-skill`.

---

> **Дисклеймер:** Это программный инструмент для анализа публичных рыночных данных и расчёта рисков, а не инвестиционная рекомендация. Данные Yahoo Finance бесплатные и неофициальные (могут задерживаться). Демо-симуляция не гарантирует будущую доходность.
