"""Teknik analiz: saf pandas ile indikatörler ve özet görünüm.

Girdi: index'i zaman damgası olan, open/high/low/close/volume sütunlu DataFrame.
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def rsi(close: pd.Series, n: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / n, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / n, adjust=False).mean()
    rs = gain / loss.replace(0, np.nan)
    out = 100 - 100 / (1 + rs)
    return out.fillna(100.0)  # hiç kayıp yoksa RSI = 100


def macd(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    line = ema(close, fast) - ema(close, slow)
    sig = ema(line, signal)
    return line, sig, line - sig


def bollinger(close: pd.Series, n: int = 20, k: float = 2.0):
    mid = close.rolling(n).mean()
    std = close.rolling(n).std()
    return mid - k * std, mid, mid + k * std


def atr(df: pd.DataFrame, n: int = 14) -> pd.Series:
    prev = df["close"].shift()
    tr = pd.concat(
        [df["high"] - df["low"], (df["high"] - prev).abs(), (df["low"] - prev).abs()], axis=1
    ).max(axis=1)
    return tr.ewm(alpha=1 / n, adjust=False).mean()


def swing_levels(df: pd.DataFrame, window: int = 5, count: int = 3) -> dict:
    """Yerel tepe/dip noktalarından en yakın destek ve dirençler."""
    highs = df["high"]
    lows = df["low"]
    w = 2 * window + 1
    is_peak = highs == highs.rolling(w, center=True).max()
    is_trough = lows == lows.rolling(w, center=True).min()
    price = float(df["close"].iloc[-1])
    res = sorted({round(float(v), 8) for v in highs[is_peak] if v > price})[:count]
    sup = sorted({round(float(v), 8) for v in lows[is_trough] if v < price}, reverse=True)[:count]
    return {"direncler": res, "destekler": sup}


def regime(close: float, e20: float, e50: float, e200: float | None) -> str:
    if e200 is not None and not np.isnan(e200):
        if close > e50 > e200 and e20 > e50:
            return "güçlü yükseliş trendi"
        if close < e50 < e200 and e20 < e50:
            return "güçlü düşüş trendi"
    if close > e50:
        return "yükseliş eğilimli / karışık"
    if close < e50:
        return "düşüş eğilimli / karışık"
    return "yatay"


def snapshot(df: pd.DataFrame) -> dict:
    """Ajanın okuyacağı sayısal özet. Tüm rakamlar buradan gelir, model uydurmaz."""
    if len(df) < 60:
        raise ValueError(f"Yetersiz veri: {len(df)} mum (en az 60 gerekli)")
    c = df["close"]
    e20, e50 = ema(c, 20), ema(c, 50)
    e200 = ema(c, 200) if len(df) >= 200 else None
    r = rsi(c)
    m_line, m_sig, m_hist = macd(c)
    bb_lo, bb_mid, bb_up = bollinger(c)
    a = atr(df)
    vol_ratio = df["volume"].iloc[-1] / df["volume"].rolling(20).mean().iloc[-1]

    last = float(c.iloc[-1])
    e200_last = float(e200.iloc[-1]) if e200 is not None else None
    bb_width = float((bb_up.iloc[-1] - bb_lo.iloc[-1]) / bb_mid.iloc[-1])
    bb_width_pct = float(
        ((bb_up - bb_lo) / bb_mid).rank(pct=True).iloc[-1] * 100
    )  # mevcut genişliğin tarihsel yüzdelik dilimi (sıkışma tespiti)

    def chg(n: int) -> float | None:
        return round((last / float(c.iloc[-1 - n]) - 1) * 100, 2) if len(c) > n else None

    hist_now, hist_prev = float(m_hist.iloc[-1]), float(m_hist.iloc[-2])
    signals = []
    if r.iloc[-1] > 70:
        signals.append("RSI aşırı alım bölgesinde")
    elif r.iloc[-1] < 30:
        signals.append("RSI aşırı satım bölgesinde")
    if hist_prev < 0 <= hist_now:
        signals.append("MACD yukarı kesişim (yeni)")
    elif hist_prev > 0 >= hist_now:
        signals.append("MACD aşağı kesişim (yeni)")
    if bb_width_pct < 15:
        signals.append("Bollinger sıkışması — volatilite patlaması olası")
    if vol_ratio > 2:
        signals.append(f"Hacim 20 periyot ortalamasının {vol_ratio:.1f} katı")
    if e200 is not None:
        prev_above = e50.iloc[-2] > e200.iloc[-2]
        now_above = e50.iloc[-1] > e200.iloc[-1]
        if now_above and not prev_above:
            signals.append("Golden cross (EMA50 > EMA200)")
        elif prev_above and not now_above:
            signals.append("Death cross (EMA50 < EMA200)")

    return {
        "son_mum": str(df.index[-1]),
        "fiyat": last,
        "degisim_%": {"1": chg(1), "7": chg(7), "30": chg(30)},
        "trend_rejimi": regime(last, float(e20.iloc[-1]), float(e50.iloc[-1]), e200_last),
        "ema": {
            "20": round(float(e20.iloc[-1]), 6),
            "50": round(float(e50.iloc[-1]), 6),
            "200": round(e200_last, 6) if e200_last is not None else None,
        },
        "rsi14": round(float(r.iloc[-1]), 2),
        "rsi14_onceki": round(float(r.iloc[-2]), 2),
        "macd": {
            "cizgi": round(float(m_line.iloc[-1]), 6),
            "sinyal": round(float(m_sig.iloc[-1]), 6),
            "histogram": round(hist_now, 6),
            "histogram_onceki": round(hist_prev, 6),
        },
        "bollinger": {
            "alt": round(float(bb_lo.iloc[-1]), 6),
            "orta": round(float(bb_mid.iloc[-1]), 6),
            "ust": round(float(bb_up.iloc[-1]), 6),
            "genislik": round(bb_width, 4),
            "genislik_yuzdelik": round(bb_width_pct, 1),
        },
        "atr14": round(float(a.iloc[-1]), 6),
        "atr_%": round(float(a.iloc[-1]) / last * 100, 2),
        "hacim_orani": round(float(vol_ratio), 2),
        "seviyeler": swing_levels(df),
        "sinyaller": signals,
    }
