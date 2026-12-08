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


@lru_cache(maxsize=1)
def _futures():
    import ccxt

    ex = ccxt.binanceusdm({"enableRateLimit": True})
    ex.load_markets()
    return ex


def futures_symbol(symbol: str) -> str | None:
    """SOL/USDT -> SOL/USDT:USDT (Binance vadelide işlem görüyorsa), yoksa None."""
    try:
        fs = f"{symbol}:USDT"
        return fs if fs in _futures().markets else None
    except Exception:
        return None


_funding_cache: dict[str, tuple[float, float | None]] = {}


def funding_pct(symbol: str, max_age: int = 300) -> float | None:
    """Vadeli fonlama oranı (% / 8 saat), 5 dk önbellekli. Vadeli yoksa ya da alınamazsa None."""
    import time

    hit = _funding_cache.get(symbol)
    if hit and time.time() - hit[0] < max_age:
        return hit[1]
    val = None
    try:
        fs = futures_symbol(symbol)
        if fs:
            val = round(float(_futures().fetch_funding_rate(fs)["fundingRate"]) * 100, 4)
    except Exception:
        val = None
    _funding_cache[symbol] = (time.time(), val)
    return val


def funding_history(symbol: str, since_ms: int) -> list[tuple[int, float]]:
    """Geçmiş fonlama oranları [(zaman_ms, %)] (geçmiş veride deneme için)."""
    fs = futures_symbol(symbol)
    if not fs:
        return []
    rows = _futures().fetch_funding_rate_history(fs, since=since_ms, limit=1000)
    return [(int(r["timestamp"]), float(r["fundingRate"]) * 100) for r in rows if r.get("fundingRate") is not None]


def futures_info(symbol: str) -> dict:
    """Vadeli piyasa durumu: fonlama oranı ve açık pozisyon (kalabalık tarafı anlamak için)."""
    fs = futures_symbol(symbol)
    if not fs:
        return {"vadeli": False, "not": "Binance vadelide yok: yalnız spot long yapılabilir, kaldıraç/short yok."}
    ex = _futures()
    out = {"vadeli": True}
    try:
        fr = ex.fetch_funding_rate(fs)["fundingRate"]
        out["fonlama_%"] = round(fr * 100, 4)
        out["fonlama_yorum"] = ("long tarafı kalabalık (long'lar ödüyor)" if fr > 0.0003 else
                                "short tarafı kalabalık (short'lar ödüyor)" if fr < -0.0001 else "dengeli")
    except Exception as exc:
        out["fonlama_hata"] = str(exc)[:100]
    try:
        oi = ex.fetch_open_interest(fs)
        out["acik_pozisyon_usd"] = round(float(oi.get("openInterestValue") or 0))
    except Exception:
        pass
    return out
