# Setup #4 v2 — Earnings Beat Fade at Major Level

Setup #4 catches mega-cap earnings beats that gap up into a major wall and start failing premarket. The Apr 30, 2026 AMZN/GOOG cluster exposed the old blind spot: the wall is not always a clean round number or absolute ATH.

## Scanner Logic

Base conditions:

- Earnings in the last session and EPS or revenue beat.
- Gap up at least 5%, or at least 2% for mega-cap tickers.
- Ticker is trading into at least one major wall.
- Premarket price is monitored for failure to hold the PM high before entry.

Major-wall conditions:

- Within 3% of all-time high.
- Within 3% of 20-day high.
- Within 3% of 6-month high.
- Within 1.5% of a per-ticker psychological level from `data/psych_levels.json`.
- Within 2% of a generic round number.

## Earnings Cluster Day

A cluster day is active when two or more mega-cap tickers report in the after-hours session before today’s open or before market open today. The current implementation uses FMP earnings-calendar rows plus a conservative mega-cap ticker list.

When active, morning-fresh alerts surface:

- Cluster tickers in the scan header.
- Cluster-day guardrail text on Setup #4 movers.
- Thursday seasonality as an additional caution when relevant.

## Deliberate Non-Changes

The main consolidator threshold is not lowered yet. `morning-fresh` does not currently route through `alert_consolidator.py`, and the threshold drop should wait for a historical fade-rate backtest.

## Calibration Backtest

Before enabling threshold reductions or hourly-cap bypasses, test the last 24 months of mega-cap earnings days:

- Single mega-cap days vs. cluster days.
- Gap-up fade rate by 11:00 ET.
- Average open-to-11:00 fade size.
- Thursday cluster days vs. other weekdays.

Only ship threshold changes if cluster days show a meaningful edge over single-name earnings days.
