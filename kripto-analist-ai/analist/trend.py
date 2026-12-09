"""Trend takibi (ücretsiz, LLM yok): büyük coinlerde 4 saatlik kırılım + iz süren stop.

Klasik trend takipçilerinin (ör. "kaplumbağa" kuralları) sade hali:
- Giriş: 4 saatlik mum son 55 mumun (≈9 gün) en yükseğinin ÜSTÜNDE kapanır (yeni kırılım) ve fiyat günlük
  EMA200'ün üstündedir → LONG. Tersi (55 mumun en düşüğünün altında, günlük EMA200 altında) → SHORT.
- Stop: girişten 3 ATR (4 saatlik). Sabit hedef YOK: stop fiyatın 3 ATR arkasından gelir (iz süren stop).
  Az sayıda büyük trendi yakalar; yatay piyasada küçük küçük stop olur. Kazanma oranı düşük (%30-40) olabilir,
  kâr büyük kazananlardan gelir.
- Yalnız büyük, likit coinler. En fazla 60 gün.
Geçmiş veride (~3 yıl) aynı kurallar mum mum denenir; kanıtlanmış zarar ettiriyorsa canlıda durur.
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

log = logging.getLogger(__name__)

COINS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT", "DOGE/USDT", "ADA/USDT", "AVAX/USDT",
         "LINK/USDT", "LTC/USDT"]
TF, UST = "4h", "1d"
BREAKOUT = 55
STOP_ATR = 3.0
MAX_DAYS = 60
BARS = 6 * 365 * 3          # ~3 yıl 4 saatlik mum
EMA_DAYS = 200
WARMUP = 60
MAX_LEV = 2.0


def indicators(df: pd.DataFrame, dfd: pd.DataFrame) -> pd.DataFrame:
    """Geleceği görmeden: kırılım seviyeleri önceki mumlardan, günlük EMA200 yalnız KAPANMIŞ günlerden."""
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    out = pd.DataFrame(index=df.index)
    out["close"] = c
    out["atr"] = tr.ewm(alpha=1 / 14, adjust=False).mean()
    out["hh"] = h.rolling(BREAKOUT).max().shift(1)
    out["ll"] = l.rolling(BREAKOUT).min().shift(1)
    ema = dfd["close"].ewm(span=EMA_DAYS, adjust=False).mean()
    ema.index = ema.index + pd.Timedelta(days=1)          # gün kapanınca kullanılabilir
    out["ema_d"] = ema.reindex(out.index, method="ffill")
    if len(dfd) < EMA_DAYS:
        out["ema_d"] = np.nan                               # yeterli günlük veri yoksa trend filtresi yok: işlem yok
    return out


def signal_at(ind: pd.DataFrame, i: int) -> str | None:
    """i. (kapanmış) mumda YENİ kırılım var mı? 'long' | 'short' | None."""
    if i < 1:
        return None
    r, p = ind.iloc[i], ind.iloc[i - 1]
    if any(pd.isna(x) for x in (r.hh, r.ll, r.ema_d, r.atr, p.hh, p.ll)) or r.atr <= 0:
        return None
    if r.close > r.hh and p.close <= p.hh and r.close > r.ema_d:
        return "long"
    if r.close < r.ll and p.close >= p.ll and r.close < r.ema_d:
        return "short"
    return None


def plan(sym: str, yon: str, price: float, atr: float, now: datetime) -> dict:
    """add_signal'e verilecek plan (bitis dahil)."""
    from .agent import safe_leverage

    sign = 1 if yon == "long" else -1
    lo, hi = price * 0.998, price * 1.002
    risk = STOP_ATR * atr
    stop = price - sign * risk
    far = price + sign * 50 * risk                         # ulaşılmaz: sabit hedef yok, iz süren stop çıkarır
    stop_pct = risk / price * 100
    return {
        "sembol": sym, "yon": yon, "mod": "kural", "zaman_dilimi": TF, "olusturma_fiyati": price,
        "giris_alt": lo, "giris_ust": hi, "stop": stop, "hedef1": far, "hedef2": far,
        "guven": 0.5, "kurulum": f"kural|trend|{yon}|kirilim|-", "iz_mesafe": risk, "iz_bastan": 1,
        "kaldirac": min(MAX_LEV, safe_leverage(stop_pct)),
        "bitis": (now + timedelta(days=MAX_DAYS)).isoformat(timespec="seconds"),
        "gerekce": (f"TREND TAKİBİ (kural, Claude incelemedi): 4 saatlik mum son {BREAKOUT} mumun "
                    f"{'en yükseğinin üstünde' if yon == 'long' else 'en düşüğünün altında'} kapandı ve fiyat günlük "
                    f"EMA{EMA_DAYS}'ün {'üstünde' if yon == 'long' else 'altında'}. Stop {STOP_ATR:g} ATR "
                    f"(%{stop_pct:.1f}); sabit hedef yok, stop fiyatın arkasından gelir. Kazanma oranı düşük olabilir, "
                    "kâr az sayıdaki büyük trendden gelir."),
    }


# ---------------- geçmiş veride deneme ----------------

def simulate(sym: str, df: pd.DataFrame, dfd: pd.DataFrame) -> list[dict]:
    from . import backtest

    ind = indicators(df, dfd)
    highs, lows, closes = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    step = pd.Timedelta(hours=4)
    times = [(t + step).to_pydatetime() for t in df.index]
    trades, i, n = [], WARMUP, len(df)
    while i < n - 2:
        yon = signal_at(ind, i)
        if not yon:
            i += 1
            continue
        p = plan(sym, yon, float(closes[i]), float(ind["atr"].iloc[i]), times[i])
        s = dict(p) | {"id": 0, "durum": "bekliyor", "stop_guncel": p["stop"], "tp1_vuruldu": 0}
        s, j = backtest._simulate_trade(s, i + 1, highs, lows, closes, times)
        if s["durum"] == "kapandi":
            e = s["giris_fiyati"]
            stop_pct = abs(e - s["stop"]) / e * 100
            trades.append({"sembol": sym, "yon": yon, "zaman": times[i].isoformat(timespec="minutes"),
                           "saat": 0, "r": backtest.net_r(float(s["r_katsayi"]), stop_pct),
                           "kurulum": p["kurulum"], "puan": 0.0, "btc_1s": 0.0, "sonuc": s["sonuc"],
                           "stop_pct": round(stop_pct, 3)})
        i = j + 1
    return trades


def learn(kb, changes: list[str], data: dict | None = None) -> list[str]:
    """~3 yıllık 4 saatlik veride trend takibi: kazandırıyor mu? (karar: gecmis_strateji_trend)"""
    from . import backtest, stats

    trades = []
    for sym in COINS if data is None else list(data):
        try:
            if data is None:
                df = backtest.fetch(sym, TF, BARS)
                dfd = backtest.fetch(sym, UST, BARS // 6 + EMA_DAYS + 10)
            else:
                df, dfd = data[sym]
            if len(df) < WARMUP + 100:
                continue
            trades += simulate(sym, df, dfd)
        except Exception as exc:
            log.warning("trend denemesi verisi alınamadı %s: %s", sym, exc)
    kb.replace_backtest(trades, "trend")
    rs = [t["r"] for t in trades]
    v, s = backtest._set_verdict(kb, "trend", rs, changes)
    longs = stats.summarize([t["r"] for t in trades if t["yon"] == "long"])
    shorts = stats.summarize([t["r"] for t in trades if t["yon"] == "short"])
    big = sum(t["r"] >= 3 for t in trades)
    return [f"📈 Trend takibi ({len({t['sembol'] for t in trades})} büyük coin, 4 saatlik, ~3 yıl): "
            f"{stats.describe(s)} {backtest.VERDICT_MARK[v]}",
            f"   long: {stats.describe(longs)} · short: {stats.describe(shorts)}",
            f"   3R'den büyük kazanç: {big} işlem (trend takibinin kârı bunlardan gelir)"]


# ---------------- canlı ----------------

def scan(now: datetime | None = None) -> list[dict]:
    """Son KAPANMIŞ 4 saatlik mumda yeni kırılım olan büyük coinler: [{sembol, yon, fiyat, atr}]."""
    from . import market_data

    now = now or datetime.now(timezone.utc)
    out = []
    for sym in COINS:
        try:
            df = market_data.ohlcv(sym, TF, limit=BREAKOUT + 80)
            dfd = market_data.ohlcv(sym, UST, limit=EMA_DAYS + 30)
            closed = df[df.index + pd.Timedelta(hours=4) <= pd.Timestamp(now)]   # oluşan mum hariç
            if len(closed) < BREAKOUT + 3:
                continue
            ind = indicators(closed, dfd)
            yon = signal_at(ind, len(ind) - 1)
            if yon:
                out.append({"sembol": sym, "yon": yon, "fiyat": float(df["close"].iloc[-1]),
                            "atr": float(ind["atr"].iloc[-1])})
        except Exception as exc:
            log.warning("trend taraması %s: %s", sym, exc)
    return out
