# Track 1 — Real 6-month Slack backtest

The VPS pipeline falls back to `intraday.log` + `alerts.log` when Slack auth is missing. That replay is **~30 trading days**, not 180. MASTER §10 now labels it provisional; this doc is how to run the definitive sample.

## Slack app setup (~15 min)

1. [api.slack.com/apps](https://api.slack.com/apps) → your bot (or create one).
2. **OAuth scopes** (Bot Token Scopes):
   - `channels:history` — public alert channel
   - `groups:history` — if the channel is private
   - `channels:read` / `groups:read` — optional, for channel name in logs
3. **Install app** to workspace → copy **Bot User OAuth Token** (`xoxb-...`).
4. **Invite the bot** to the alerts channel (`/invite @YourBot`).

## VPS (from your machine — no background-terminal paste)

1. Create **`.slack-bot-token`** in the repo root (one line: `xoxb-...`). File is gitignored.
2. Run:

```powershell
cd c:\Users\Art\VScode\setup-sniper
.\scripts\install_slack_token_local.ps1
```

This writes `SLACK_BOT_TOKEN` to `/root/setup-sniper/.env` and runs the smoke test.

## Run (unattended)

```bash
ssh root@167.88.43.61
cd /root/setup-sniper
bash analysis/_start_vps_pipeline.sh
# or: nohup bash analysis/_run_six_month_vps.sh > analysis/six_month/pipeline.log 2>&1 &
tail -f analysis/six_month/pipeline.log
```

Expect **hours** of Polygon scoring on first cold run (quota preflight prints estimate). Resume is safe: `run_six_month_score.py` continues from existing CSV.

## Deliverable

When finished, §10 in `analysis/six_month/MASTER.md` will say **6-Month** in the title and use “at 6-month scale” (no provisional proviso). Send that §10 block for closure.

## Pre-commit (unchanged)

| Result | Action |
|--------|--------|
| NO_EDGE_DEFINITIVE at 5× sample | Continue setup R&D; archive current scanners |
| SHIP on a previously dead setup | Pause R&D; discuss regime vs luck; 5% live trial |
| PARTIAL_REGIME | Continue R&D; small live test only with high bar |
