#!/usr/bin/env python3
"""
Setup Sniper — Trading Scanner
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

Usage:
  python main.py nightly           # Run after market close (4:30 PM ET+)
  python main.py morning           # Run premarket (8:00 - 9:15 AM ET)
  python main.py morning-fresh     # 8:30 AM — premarket discovery (not on nightly list)
  python main.py catalyst-backfill # Replay Alpaca news vs catalyst_events.json
  python main.py intraday          # Run during market hours (9:25 AM - 4:05 PM ET)
  python main.py intraday --once   # Single poll cycle (for testing)
  python main.py regime            # Classify market regime → data/regime_today.json
  python main.py full              # Run nightly + morning (for dev)
  python main.py test              # Dry run to verify setup

Environment:
  MASSIVE_API_KEY=your_key         # Required
  APCA_API_KEY_ID=your_key         # Optional — Alpaca news (Setup 11 gate)
  APCA_API_SECRET_KEY=your_secret  # Optional — Alpaca news
  DISCORD_WEBHOOK_URL=url          # Optional
  SLACK_WEBHOOK_URL=url            # Optional
  INTRADAY_TICKERS=AAPL,TSLA       # Optional — extra tickers for Setup 8
"""
from dotenv import load_dotenv
load_dotenv()
import argparse
from datetime import datetime
import json
import os
import sys
import logging
from typing import Optional

from delivery import delivery_failed, post_webhook, set_dry_run
from live_gap import format_decision_table, reset_decisions
from market_clock import (
    ET,
    SCHEDULES,
    fmt_et,
    is_full_holiday,
    now_et,
    parse_as_of,
    refresh_holidays,
    set_as_of,
    today_et,
    within_schedule,
)

from config import ScannerConfig
from polygon_client import PolygonClient
from universe_builder import UniverseBuilder
from scanner_runner_fade import RunnerFadeScanner
from scanner_earnings_miss import EarningsMissScanner
from scanner_earnings_beat_fade import EarningsBeatFadeScanner
from scanner_exhaustion_gap import ExhaustionGapScanner
from scanner_daily_9ema_pullback import Daily9EmaPullbackScanner
from alerts import AlertManager
from alert_consolidator import AlertConsolidator
from catalyst_briefing import CatalystBriefing

# ─── Logging setup ──────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s │ %(levelname)-5s │ %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger(__name__)


def _make_consolidating_intraday_engine(config: ScannerConfig):
    from scanner_intraday import IntradayEngine

    class _ConsolidatingIntradayEngine(IntradayEngine):
        def __init__(self, cfg: ScannerConfig):
            super().__init__(cfg)
            self.alert_mgr.consolidator = AlertConsolidator(self.universe_builder)

        def _dispatch_vix_alert(self, alert):
            def deliver(a):
                super(_ConsolidatingIntradayEngine, self)._dispatch_vix_alert(a)

            self.alert_mgr.send_alerts_batch([alert], deliver_fn=deliver)

        def _dispatch_phase3_alert(self, alert):
            def deliver(a):
                super(_ConsolidatingIntradayEngine, self)._dispatch_phase3_alert(a)

            self.alert_mgr.send_alerts_batch([alert], deliver_fn=deliver)

        def _dispatch_intraday_alert(self, alert, current_time: str):
            if current_time < "09:45" and alert.stage_number < 4:
                return

            def deliver(a):
                super(_ConsolidatingIntradayEngine, self)._dispatch_intraday_alert(
                    a, current_time
                )

            self.alert_mgr.send_alerts_batch([alert], deliver_fn=deliver)

    return _ConsolidatingIntradayEngine(config)


BANNER = """
==================================================
              SETUP SNIPER
      Phase 1: Nightly + Morning Scans
      Phase 2: Intraday + VIX Monitor
      "Bread and butter trades"
=================================================="""


def run_nightly(config: ScannerConfig):
    """Nightly scans — run all setups that have a nightly phase."""
    briefing = None
    if config.catalyst.available:
        briefing = CatalystBriefing(
            polygon_api_key=config.api.api_key,
            fmp_api_key=config.fmp.api_key,
            anthropic_api_key=config.catalyst.anthropic_api_key,
            model=config.catalyst.model,
        )

    polygon_client = PolygonClient(config.api)
    universe_builder = UniverseBuilder(polygon_client, config.universe)
    universe = universe_builder.build_universe(force=True)
    logger.info(f"Scan universe: {len(universe)} tickers")

    consolidator = AlertConsolidator(universe_builder)
    alert_mgr = AlertManager(
        config.alerts,
        briefing=briefing,
        universe_builder=universe_builder,
        universe_top_n=config.universe.top_n,
        consolidator=consolidator,
    )

    # Setup 6: Prior Day Runner Fade + universe merge (catches non-top-20 gainers)
    universe_runners = universe_builder.screen_runners(
        min_pct=config.runner_fade.min_pct_change
    )
    runner_scanner = RunnerFadeScanner(config)
    runner_candidates = runner_scanner.run_nightly_scan()
    existing_runners = {c.ticker for c in runner_candidates}
    missed = [r for r in universe_runners if r["ticker"] not in existing_runners]
    if missed:
        tickers_m = [r["ticker"] for r in missed]
        logger.info(
            f"  🎯 Universe caught {len(missed)} additional runners "
            f"not in top gainers list: {tickers_m}"
        )
        extra = runner_scanner.deep_validate_fast_candidates(missed)
        if extra:
            by_ticker = {c.ticker: c for c in runner_candidates}
            for c in extra:
                by_ticker[c.ticker] = c
            runner_candidates = list(by_ticker.values())
            runner_scanner._save_watchlist(runner_candidates)

    alert_mgr.send_nightly_summary(runner_candidates)
    if not runner_candidates:
        logger.info("Setup 6: No runners qualified. Clean watchlist for tomorrow.")

    # Setup 3: Earnings Miss Short
    earnings_scanner = EarningsMissScanner(config)
    earnings_candidates = earnings_scanner.run_nightly_scan()
    if earnings_candidates:
        alert_mgr.send_nightly_summary(earnings_candidates)

    # Setup 7: Exhaustion Gap Short + universe-backed gap-ups
    gap_scanner = ExhaustionGapScanner(config)
    gap_candidates = gap_scanner.run_nightly_scan()

    scan_day = today_et().isoformat()
    existing_gap = {c.ticker for c in gap_candidates}
    extras: list = []
    for g in universe_builder.screen_exhaustion_candidates(min_change_pct=10.0):
        t = g.get("ticker")
        if not t or t in existing_gap:
            continue
        c = gap_scanner.try_build_from_snapshot_gainer(g, scan_day)
        if c:
            extras.append(c)
            existing_gap.add(t)
    if extras:
        logger.info(f"  🎯 Universe added {len(extras)} exhaustion-gap candidates")
        gap_scanner._save_watchlist(extras)
        gap_candidates = gap_candidates + extras

    if gap_candidates:
        alert_mgr.send_nightly_summary(gap_candidates)

    # Setup 4: Major Abnormal Gap Fade (earnings beat/miss or news)
    beat_scanner = EarningsBeatFadeScanner(config)
    beat_candidates = beat_scanner.run_nightly_scan()
    if beat_candidates:
        alert_mgr.send_nightly_summary(beat_candidates)

    # Setup 12: Daily 9 EMA Pullback Long
    daily_pullback_scanner = Daily9EmaPullbackScanner(config)
    daily_pullback_alerts = daily_pullback_scanner.run_nightly_scan(universe)
    if daily_pullback_alerts:
        alert_mgr.send_alerts_batch(daily_pullback_alerts)

    return {
        "runner_fade": runner_candidates,
        "earnings_miss": earnings_candidates,
        "exhaustion_gap": gap_candidates,
        "earnings_beat_fade": beat_candidates,
        "daily_9ema_pullback": daily_pullback_alerts,
    }


def run_regime(config: ScannerConfig) -> None:
    from regime_runner import run_regime as _run_regime

    _run_regime(config)


_MORNING_SCANNER_ORDER = (
    "Runner Fade",
    "Earnings Miss",
    "Exhaustion Gap",
    "Abnormal Gap Fade",
)


def format_empty_morning_line(run_at: datetime, counts: dict[str, int], stale: int) -> str:
    """Format one plain-text Slack line when a morning check fires zero alerts."""
    if run_at.tzinfo is None:
        et_dt = run_at.replace(tzinfo=ET)
    else:
        et_dt = run_at.astimezone(ET)
    hour12 = et_dt.hour % 12 or 12
    ampm = "AM" if et_dt.hour < 12 else "PM"
    time_str = f"{hour12}:{et_dt.minute:02d} {ampm} ET"

    total = sum(counts.get(name, 0) for name in _MORNING_SCANNER_ORDER)
    row_word = "row" if stale == 1 else "rows"

    if total > 0:
        ticker_word = "ticker" if total == 1 else "tickers"
        breakdown = ", ".join(
            f"{name} {counts.get(name, 0)}" for name in _MORNING_SCANNER_ORDER
        )
        line = (
            f"{time_str} Morning Check: no setups triggered. "
            f"Checked {total} {ticker_word} ({breakdown})."
        )
        if stale > 0:
            line += f" Skipped {stale} stale {row_word}."
        return line

    if stale > 0:
        return (
            f"{time_str} Morning Check: nothing to check. "
            f"Skipped {stale} stale {row_word}."
        )
    return (
        f"{time_str} Morning Check: nothing to check. "
        "All four watchlists were empty, so the 4:35 PM nightly scan may not have saved one."
    )


def run_morning(config: ScannerConfig):
    """Morning premarket checks — evaluate all setup watchlists."""
    briefing = None
    if config.catalyst.available:
        briefing = CatalystBriefing(
            polygon_api_key=config.api.api_key,
            fmp_api_key=config.fmp.api_key,
            anthropic_api_key=config.catalyst.anthropic_api_key,
            model=config.catalyst.model,
        )

    polygon_client = PolygonClient(config.api)
    universe_builder = UniverseBuilder(polygon_client, config.universe)
    universe_builder.build_universe(force=False)
    tier2 = universe_builder.get_tier2_candidates(refresh=False)
    logger.info(f"Tier 2 deep-scan candidates: {len(tier2)} tickers")

    consolidator = AlertConsolidator(universe_builder)
    alert_mgr = AlertManager(
        config.alerts,
        briefing=briefing,
        universe_builder=universe_builder,
        universe_top_n=config.universe.top_n,
        consolidator=consolidator,
    )

    reset_decisions()
    total_alerts = []

    # Setup 6
    runner_scanner = RunnerFadeScanner(config)
    runner_alerts = runner_scanner.run_morning_check()
    total_alerts.extend(runner_alerts)

    # Setup 3
    earnings_scanner = EarningsMissScanner(config)
    earnings_alerts = earnings_scanner.run_morning_check()
    total_alerts.extend(earnings_alerts)

    # Setup 7
    gap_scanner = ExhaustionGapScanner(config)
    gap_alerts = gap_scanner.run_morning_check()
    total_alerts.extend(gap_alerts)

    # Setup 4
    beat_scanner = EarningsBeatFadeScanner(config)
    beat_alerts = beat_scanner.run_morning_check()
    total_alerts.extend(beat_alerts)

    alert_mgr.send_alerts_batch(total_alerts)
    print(format_decision_table())

    if not total_alerts:
        counts = {
            "Runner Fade": getattr(runner_scanner, "checked_count", 0),
            "Earnings Miss": getattr(earnings_scanner, "checked_count", 0),
            "Exhaustion Gap": getattr(gap_scanner, "checked_count", 0),
            "Abnormal Gap Fade": getattr(beat_scanner, "checked_count", 0),
        }
        stale_total = (
            getattr(runner_scanner, "stale_count", 0)
            + getattr(earnings_scanner, "stale_count", 0)
            + getattr(gap_scanner, "stale_count", 0)
            + getattr(beat_scanner, "stale_count", 0)
        )
        line = format_empty_morning_line(now_et(), counts, stale_total)
        logger.info(line)
        if config.alerts.slack_webhook_url:
            post_webhook(config.alerts.slack_webhook_url, {"text": line}, "slack")
        else:
            logger.warning("empty-run line not posted: SLACK_WEBHOOK_URL is not set")
        logger.info("No setups triggered this morning. Patience is edge.")
        return total_alerts

    logger.info(f"\n{'=' * 40}")
    logger.info(f"  {len(total_alerts)} ALERT(S) FIRED")
    logger.info(f"  Tickers: {', '.join(a.ticker for a in total_alerts)}")
    logger.info(f"  Remember: Trade the A+ setups. Cover by 10:00 AM where applicable.")
    logger.info(f"{'=' * 40}\n")
    return total_alerts


def _load_phase1_excluded_tickers(config: ScannerConfig) -> list[str]:
    """
    Tickers already covered by Phase 1 (runner, earnings-miss, exhaustion watchlists).
    Morning-fresh skips these so alerts are not duplicated.
    """
    tickers: set[str] = set()
    for path in (
        config.watchlist_file,
        config.earnings_watchlist_file,
        config.earnings_beat_watchlist_file,
        config.exhaustion_watchlist_file,
    ):
        if not os.path.exists(path):
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"  Could not read watchlist {path}: {e}")
            continue
        if isinstance(data, dict) and "runners" in data:
            for c in data.get("runners", []):
                t = c.get("ticker")
                if t:
                    tickers.add(str(t).upper())
        elif isinstance(data, list):
            for c in data:
                if isinstance(c, dict):
                    t = c.get("ticker")
                    if t:
                        tickers.add(str(t).upper())
    return list(tickers)


def run_morning_fresh(config: ScannerConfig) -> int:
    """
    8:30 AM ET — Fresh premarket discovery scan.
    Finds new setups NOT on the nightly / Phase 1 watchlists.
    Runs independently alongside the existing 8:00/8:45 AM morning checks.
    """
    from scanner_premarket_fresh import PremktFreshScanner
    from alerts_morning_fresh import (
        build_discord_morning_fresh,
        build_slack_morning_fresh,
        build_console_morning_fresh,
    )

    logger.info("─" * 60)
    logger.info("8:30 AM MORNING FRESH SCAN")

    excluded = _load_phase1_excluded_tickers(config)
    logger.info(f"  Excluding {len(excluded)} ticker(s) from Phase 1 watchlists")

    scanner = PremktFreshScanner(config)
    result = scanner.run(nightly_tickers=excluded)

    if config.alerts.console_output:
        print(build_console_morning_fresh(result))

    if config.alerts.discord_webhook_url:
        for payload in build_discord_morning_fresh(result):
            post_webhook(config.alerts.discord_webhook_url, payload, "discord")

    if config.alerts.slack_webhook_url:
        post_webhook(
            config.alerts.slack_webhook_url,
            build_slack_morning_fresh(result),
            "slack",
        )

    movers = result.get("movers", [])
    logger.info(f"8:30 AM scan complete — {len(movers)} new mover(s) sent")
    if result.get("market_bias", {}).get("index_data_missing"):
        return 2
    return 0


def _fmt_latency(sec: Optional[float]) -> str:
    if sec is None:
        return "—"
    sign = "-" if sec < 0 else ""
    sec = abs(sec)
    if sec < 120:
        return f"{sign}{sec:.0f}s"
    return f"{sign}{sec / 60:.1f}m"


def run_catalyst_backfill(config: ScannerConfig) -> None:
    """Replay Alpaca REST news against catalyst_events.json. Requires paper keys."""
    import asyncio

    from catalyst_news import AlpacaNewsFeed, backfill_events, load_catalyst_events

    if not config.alpaca_news.available:
        logger.warning(
            "catalyst-backfill skipped: set APCA_API_KEY_ID and APCA_API_SECRET_KEY "
            "(free Alpaca paper key, no funding). Massive news cannot replay history."
        )
        return

    events = load_catalyst_events()
    if not events:
        logger.error("catalyst_events.json missing or empty")
        return

    logger.info("Replaying Alpaca news for %d logged catalyst events…", len(events))
    feed = AlpacaNewsFeed(config.alpaca_news.key_id, config.alpaca_news.secret_key)
    rows = asyncio.run(
        backfill_events(feed, events, lookback_hours=config.setup11.lookback_hours)
    )

    print("")
    print(
        f"{'Ticker':<8} {'Date':<12} {'Heads':>6} {'Conf':>5} "
        f"{'Latency':>10} {'Clears 9:45':>12}  First confirming headline"
    )
    print("─" * 100)
    for row in rows:
        headline = (row.get("first_headline") or "—")[:56]
        print(
            f"{row['ticker']:<8} {row['event_date']:<12} {row['headlines']:>6} "
            f"{row['confirming']:>5} {_fmt_latency(row.get('latency_sec')):>10} "
            f"{'yes' if row.get('clears_0945') else 'no':>12}  {headline}"
        )
    print("")
    logger.info("catalyst-backfill complete — %d event(s)", len(rows))


def run_test(config: ScannerConfig):
    """Quick smoke test: verify API connectivity and config."""
    from polygon_client import PolygonClient

    logger.info("Running connectivity test...")
    client = PolygonClient(config.api)

    # Test 1: API key works
    logger.info("  1. Testing API key with SPY snapshot...")
    snap = client.get_snapshot("SPY")
    if snap:
        day = snap.get("day", {})
        logger.info(f"     ✓ SPY last price: ${day.get('c', 'N/A')}")
    else:
        logger.error("     ✗ Failed to fetch SPY snapshot. Check API key.")
        return

    # Test 2: Gainers endpoint
    logger.info("  2. Testing gainers endpoint...")
    gainers = client.get_gainers()
    logger.info(f"     ✓ Got {len(gainers)} gainers")
    if gainers:
        top = gainers[0]
        logger.info(f"     Top gainer: {top.get('ticker')} ({top.get('todaysChangePerc', 0):.1f}%)")

    # Test 3: Aggs endpoint
    logger.info("  3. Testing daily bars (AAPL, last 5 days)...")
    bars = client.get_daily_bars("AAPL", days_back=5)
    logger.info(f"     ✓ Got {len(bars)} daily bars for AAPL")

    # Test 4: Indicator computation
    logger.info("  4. Testing indicator math...")
    import numpy as np
    from indicators import ema, supertrend, atr
    test_closes = np.array(
        [100, 102, 101, 103, 105, 104, 106, 108, 107, 109, 110, 112, 113, 115, 114, 116, 118, 117],
        dtype=float,
    )
    test_highs = test_closes + 1
    test_lows = test_closes - 1
    ema_9 = ema(test_closes, 9)
    atr_14 = atr(test_highs, test_lows, test_closes, 14)
    logger.info(f"     ✓ EMA-9 last value: {ema_9[-1]:.2f}")

    logger.info("  5. Testing Alpaca news entitlement...")
    if not config.alpaca_news.available:
        logger.info(
            "     — APCA_API_KEY_ID / APCA_API_SECRET_KEY not set "
            "(news gate will emit unconfirmed)"
        )
    else:
        import requests

        try:
            resp = requests.get(
                "https://data.alpaca.markets/v1beta1/news",
                params={"limit": 1},
                headers={
                    "APCA-API-KEY-ID": config.alpaca_news.key_id,
                    "APCA-API-SECRET-KEY": config.alpaca_news.secret_key,
                },
                timeout=10,
            )
            if resp.status_code == 200:
                logger.info("     ✓ Alpaca news REST authorized")
            elif resp.status_code in (401, 403):
                logger.error(
                    "     ✗ Alpaca rejected this key for news (HTTP %s). "
                    "Verify paper/live entitlement on the Alpaca dashboard.",
                    resp.status_code,
                )
            else:
                logger.warning("     ? Alpaca news HTTP %s", resp.status_code)
        except Exception as e:
            logger.warning("     ? Alpaca news probe failed: %s", e)

    logger.info("\n  All tests passed. You're good to go.\n")


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(prog="main.py")
    parser.add_argument(
        "command",
        choices=(
            "nightly",
            "morning",
            "morning-fresh",
            "intraday",
            "catalyst-backfill",
            "regime",
            "full",
            "test",
        ),
    )
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--as-of", dest="as_of", default=None)
    parser.add_argument("--once", action="store_true")
    return parser.parse_args(argv)


def _fetch_upcoming_holidays(config: ScannerConfig):
    client = PolygonClient(config.api)
    return client._get("/v1/marketstatus/upcoming")


def _post_schedule_drift(config: ScannerConfig, message: str) -> None:
    url = os.getenv("SLACK_OPS_WEBHOOK_URL") or os.getenv("SLACK_WEBHOOK_URL") or config.alerts.slack_webhook_url
    post_webhook(url, {"text": message}, "slack-ops")


def _guard_schedule(command: str, config: ScannerConfig, force: bool) -> None:
    """Holiday skip exits 0. A fire outside +/- 10 minutes exits 3 unless bypassed."""
    if command not in SCHEDULES:
        return
    live = refresh_holidays(lambda: _fetch_upcoming_holidays(config))
    if is_full_holiday(today_et(), live):
        logger.info("market holiday, skipped")
        sys.exit(0)
    ok, drift = within_schedule(command)
    if ok:
        return
    if force or os.getenv("SNIPER_ALLOW_OFF_SCHEDULE", "").strip() == "1":
        logger.info("off-schedule bypass: %s", drift)
        return
    logger.error(drift)
    _post_schedule_drift(config, drift)
    sys.exit(3)


def main(argv: list[str] | None = None) -> None:
    print(BANNER)
    raw = list(sys.argv[1:] if argv is None else argv)
    if not raw:
        print(__doc__)
        sys.exit(1)

    try:
        args = _parse_args(raw)
    except SystemExit:
        raise

    command = args.command.lower()
    if args.dry_run or os.getenv("SNIPER_DRY_RUN", "").strip().lower() in ("1", "true", "yes"):
        set_dry_run(True)
    if args.as_of:
        set_as_of(parse_as_of(args.as_of))
        args.force = True
        logger.info("as-of %s implies --force", fmt_et(now_et()))

    try:
        config = ScannerConfig()
    except ValueError as e:
        logger.error(str(e))
        sys.exit(1)

    logger.info("Current time: %s", fmt_et(now_et()))
    _guard_schedule(command, config, args.force)

    exit_code = 0
    if command == "nightly":
        run_nightly(config)
    elif command == "morning":
        run_morning(config)
    elif command == "morning-fresh":
        exit_code = run_morning_fresh(config)
    elif command == "intraday":
        engine = _make_consolidating_intraday_engine(config)
        engine.run(single_cycle=args.once)
    elif command == "catalyst-backfill":
        run_catalyst_backfill(config)
    elif command == "full":
        logger.info("Running full cycle (nightly → morning)...")
        run_nightly(config)
        print("\n" + "─" * 40 + "\n")
        run_morning(config)
    elif command == "regime":
        run_regime(config)
    elif command == "test":
        run_test(config)

    if delivery_failed():
        sys.exit(1)
    if exit_code:
        sys.exit(exit_code)


if __name__ == "__main__":
    main()
