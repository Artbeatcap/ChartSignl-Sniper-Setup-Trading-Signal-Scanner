"""
cached_price_fetcher.py — Disk-cached PriceFetcher for 6-month scoring.

Caches per (ticker, date) parquet under analysis/cache/.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import pandas as pd

import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from score_alerts import ET, PriceFetcher  # noqa: E402


class CachedPriceFetcher(PriceFetcher):
    def __init__(self, cache_dir: str | Path = "analysis/cache"):
        super().__init__()
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._base = (
            os.environ.get("MASSIVE_BASE_URL")
            or os.environ.get("POLYGON_BASE_URL")
            or "https://api.polygon.io"
        ).rstrip("/")
        self.polygon_key = os.environ.get("MASSIVE_API_KEY") or os.environ.get("POLYGON_API_KEY")

    def _cache_path(self, ticker: str, date_str: str) -> Path:
        safe = ticker.replace(":", "_")
        return self.cache_dir / f"bars_{safe}_{date_str}.parquet"

    def _polygon(self, ticker: str, date: pd.Timestamp, days_ahead: int = 0) -> pd.DataFrame | None:
        import requests

        if not self.polygon_key:
            return None
        date_str = date.strftime("%Y-%m-%d")
        path = self._cache_path(ticker, date_str)
        if path.exists():
            try:
                df = pd.read_parquet(path)
                if df.index.tz is None:
                    df.index = df.index.tz_localize(ET)
                return df
            except Exception:
                pass

        end = (date + pd.Timedelta(days=days_ahead)).strftime("%Y-%m-%d")
        start = date_str
        url = (
            f"{self._base}/v2/aggs/ticker/{ticker}/range/1/minute/"
            f"{start}/{end}?adjusted=true&sort=asc&limit=50000&apiKey={self.polygon_key}"
        )
        try:
            r = requests.get(url, timeout=20)
            r.raise_for_status()
            data = r.json()
            if data.get("resultsCount", 0) == 0:
                return None
            df = pd.DataFrame(data["results"])
            ts = pd.to_datetime(df["t"], unit="ms", utc=True)
            if isinstance(ts, pd.Series):
                df.index = pd.DatetimeIndex(ts).tz_convert(ET)
            else:
                df.index = ts.tz_convert(ET)
            df = df.rename(
                columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"}
            )
            df = df[["open", "high", "low", "close", "volume"]]
            df.to_parquet(path)
            time.sleep(0.12)
            return df
        except Exception as e:
            print(f"  polygon x {ticker} {start}: {e}")
            return None


def get_spy_bars_cached(
    fetcher: CachedPriceFetcher,
    fire_ts: pd.Timestamp,
    window_minutes: int = 5,
) -> pd.DataFrame | None:
    """SPY 1-min bars for fire_ts ± window (from cached full day)."""
    day = fire_ts.normalize()
    bars = fetcher.get_bars("SPY", day)
    if bars is None or bars.empty:
        return None
    start = fire_ts - pd.Timedelta(minutes=window_minutes)
    end = fire_ts + pd.Timedelta(minutes=window_minutes)
    return bars[(bars.index >= start) & (bars.index <= end)]
