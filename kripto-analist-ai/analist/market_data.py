"""Borsa verisi (ccxt ile, API anahtarı gerektirmeyen herkese açık uçlar)."""
from __future__ import annotations

from datetime import datetime
from functools import lru_cache

import pandas as pd

from . import config


@lru_cache(maxsize=4)
def _exchange(name: str):
    import ccxt  # isteğe bağlı bağımlılık; yalnız gerçek veri çekerken gerekir

    ex = getattr(ccxt, name)({"enableRateLimit": True})
    ex.load_markets()
    return ex


def ohlcv(symbol: str, timeframe: str = "1d", limit: int = 300, since_ms: int | None = None) -> pd.DataFrame:
    ex = _exchange(config.EXCHANGE)
    rows = ex.fetch_ohlcv(symbol, timeframe=timeframe, limit=limit, since=since_ms)
    df = pd.DataFrame(rows, columns=["ts", "open", "high", "low", "close", "volume"])
    df.index = pd.to_datetime(df.pop("ts"), unit="ms", utc=True)
    return df


def last_price(symbol: str) -> float:
    return float(_exchange(config.EXCHANGE).fetch_ticker(symbol)["last"])


def price_path(symbol: str, start: datetime, end: datetime) -> pd.DataFrame:
    """Tahmin değerlendirmesi için [start, end] aralığındaki saatlik mumlar."""
    start_ts, end_ts = _utc(start), _utc(end)
    df = ohlcv(symbol, "1h", limit=1000, since_ms=int(start_ts.timestamp() * 1000))
    return df[(df.index >= start_ts) & (df.index <= end_ts)]


def _utc(t: datetime | str) -> pd.Timestamp:
    ts = pd.Timestamp(t)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")
