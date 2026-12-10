# 6-Month Definitive Backtest

## Prerequisites

- `SLACK_BOT_TOKEN` (or `SLACK_USER_TOKEN`) with `channels:history` on `C0ALY91PCAY`
- `MASSIVE_API_KEY` (or `POLYGON_API_KEY`)
- `MASSIVE_BASE_URL=https://api.massive.com` (recommended)

```bash
pip install slack_sdk pyarrow pandas requests
```

## Run (full pipeline)

```bash
bash analysis/_run_six_month_pipeline.sh
```

Or step-by-step:

```bash
python analysis/six_month_feasibility.py
python analysis/fetch_slack_history.py --channel C0ALY91PCAY --days 180
python analysis/parse_slack_six_month.py
python analysis/run_six_month_score.py
# four per-setup reports ...
python analysis/build_six_month_master.py
```

## Output

- `analysis/six_month_alerts.jsonl` — parsed emits
- `analysis/six_month_with_spy.csv` — scored + SPY
- `analysis/six_month/MASTER.md` — **read §10**
