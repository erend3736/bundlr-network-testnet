"""Piyasa tarayıcı: borsadaki tüm likit USDT paritelerini tarar, kural tabanlı puanla en iyi
alım (long) ve açığa satış (short) fırsatı adaylarını seçer. LLM kullanmaz (ücretsiz ve hızlı); seçilen adaylar ajana gider."""
from __future__ import annotations

import logging
import os

from . import market_data, technical

log = logging.getLogger("analist.scanner")

# mod -> (ana zaman dilimi, üst zaman dilimi, ajanın ayrıca bakacağı dilimler, sinyal süresi aralığı saat)
MODES = {
    "kisa": {"ana": "5m", "ust": "1h", "ek": ["1m", "15m"], "sure": (1, 6), "ad": "Kısa süreli (1-6 saatlik işlem)"},
    "orta": {"ana": "1h", "ust": "4h", "ek": ["15m", "1d"], "sure": (8, 120), "ad": "Orta vade (1 sa - 4 sa)"},
    "uzun": {"ana": "1d", "ust": "1w", "ek": ["4h"], "sure": (72, 720), "ad": "Uzun vade (günlük)"},
}

STABLE = {"USDC", "FDUSD", "TUSD", "DAI", "USDP", "BUSD", "USDE", "USD1", "PYUSD", "EUR", "TRY", "GBP",
          "BRL", "AEUR", "EURI", "XUSD", "PAXG", "RLUSD", "USDS", "USDD", "FRAX", "LUSD", "GUSD", "USDX",
          "BFUSD", "XAUT", "EURC", "USDQ", "USDG", "USTC"}
# Hisse senedi gibi davranan tokenler ve kullanıcının eklediği hariç tutulanlar (ANALIST_HARIC="AAA,BBB")
EXCLUDE = {"NVDAB", "TSLAB", "AAPLB", "MSTRB", "COINB", "SPYB", "QQQB"} | {
    x.strip().upper() for x in os.getenv("ANALIST_HARIC", "").split(",") if x.strip()}
MIN_RANGE_PCT = 1.0  # 24 saatte %1'den az oynayan (stabil benzeri) pariteler atlanır
LEVERAGED = ("UP", "DOWN", "BULL", "BEAR")

UNIVERSE_SIZE = int(os.getenv("ANALIST_TARAMA_ADET", "120"))   # hacme göre ilk N parite
MIN_QUOTE_VOLUME = float(os.getenv("ANALIST_MIN_HACIM", "5000000"))  # 24s USDT hacmi


def universe(limit: int = UNIVERSE_SIZE) -> list[str]:
    """Hacme göre sıralanmış, stabil/kaldıraçlı tokenler hariç likit USDT spot pariteleri."""
    ex = market_data._exchange(market_data.config.EXCHANGE)
    tickers = ex.fetch_tickers()
    rows = []
    for sym, t in tickers.items():
        m = ex.markets.get(sym)
        if not m or not m.get("spot") or not m.get("active", True) or m.get("quote") != "USDT":
            continue
        base = m.get("base", "")
        if base in STABLE or base in EXCLUDE or base.endswith(LEVERAGED):
            continue
        hi, lo = t.get("high") or 0, t.get("low") or 0
        if lo and (hi / lo - 1) * 100 < MIN_RANGE_PCT:
            continue
        qv = t.get("quoteVolume") or 0
        if qv >= MIN_QUOTE_VOLUME:
            rows.append((qv, sym))
    return [s for _, s in sorted(rows, reverse=True)[:limit]]


def volatile_universe(limit: int = 30, exclude: set[str] | None = None) -> list[str]:
    """Yeterince likit pariteler içinde 24 saatte EN ÇOK oynayanlar (pump/dump denemesi için)."""
    ex = market_data._exchange(market_data.config.EXCHANGE)
    rows = []
    for sym, t in ex.fetch_tickers().items():
        m = ex.markets.get(sym)
        if not m or not m.get("spot") or not m.get("active", True) or m.get("quote") != "USDT":
            continue
        base = m.get("base", "")
        if base in STABLE or base in EXCLUDE or base.endswith(LEVERAGED) or sym in (exclude or set()):
            continue
        hi, lo, qv = t.get("high") or 0, t.get("low") or 0, t.get("quoteVolume") or 0
        if lo and qv >= MIN_QUOTE_VOLUME:
            rows.append(((hi / lo - 1) * 100, sym))
    return [s for _, s in sorted(rows, reverse=True)[:limit]]


def score(ana: dict, ust: dict) -> tuple[float, list[str]]:
    """Alım (long) fırsatı puanı. Yüksek puan = trend uyumlu, momentum dönen, makul risk."""
    pts, why = 0.0, []
    price, e = ana["fiyat"], ana["ema"]

    # Üst zaman dilimi uyumu (en önemli filtre)
    if ust["fiyat"] > ust["ema"]["50"]:
        pts += 2; why.append("üst zaman dilimi yükselişte")
    else:
        pts -= 2; why.append("üst zaman dilimi düşüşte")

    # Ana zaman dilimi trendi
    if price > e["50"]:
        pts += 1
    if e["20"] > e["50"]:
        pts += 1; why.append("EMA20 > EMA50")
    if e["200"] and e["50"] > e["200"]:
        pts += 1

    # Momentum
    h, hp = ana["macd"]["histogram"], ana["macd"]["histogram_onceki"]
    if hp < 0 <= h:
        pts += 2; why.append("MACD yukarı kesişim")
    elif h > hp:
        pts += 0.5

    # RSI: trend içinde geri çekilme ideal, aşırı alım cezalı
    r, rp = ana["rsi14"], ana["rsi14_onceki"]
    if 35 <= r <= 55 and r > rp and price > e["50"]:
        pts += 1.5; why.append(f"trend içi geri çekilmeden dönüş (RSI {r})")
    elif r < 30 and r > rp:
        pts += 1; why.append(f"aşırı satımdan dönüş (RSI {r})")
    elif r > 75:
        pts -= 2; why.append(f"aşırı alım (RSI {r})")

    # Volatilite ve hacim
    if ana["bollinger"]["genislik_yuzdelik"] < 20:
        pts += 1; why.append("Bollinger sıkışması")
    if ana["hacim_orani"] > 1.5:
        pts += 1; why.append(f"hacim artışı x{ana['hacim_orani']}")

    # Yakında direnç varsa ödül/risk kötü
    res = ana["seviyeler"]["direncler"]
    if res and (res[0] / price - 1) < ana["atr_%"] / 100:
        pts -= 1.5; why.append("hemen üstte direnç")
    return round(pts, 2), why


def score_short(ana: dict, ust: dict) -> tuple[float, list[str]]:
    """Açığa satış (short) fırsatı puanı: long kurallarının aynası."""
    pts, why = 0.0, []
    price, e = ana["fiyat"], ana["ema"]

    if ust["fiyat"] < ust["ema"]["50"]:
        pts += 2; why.append("üst zaman dilimi düşüşte")
    else:
        pts -= 2; why.append("üst zaman dilimi yükselişte")

    if price < e["50"]:
        pts += 1
    if e["20"] < e["50"]:
        pts += 1; why.append("EMA20 < EMA50")
    if e["200"] and e["50"] < e["200"]:
        pts += 1

    h, hp = ana["macd"]["histogram"], ana["macd"]["histogram_onceki"]
    if hp > 0 >= h:
        pts += 2; why.append("MACD aşağı kesişim")
    elif h < hp:
        pts += 0.5

    r, rp = ana["rsi14"], ana["rsi14_onceki"]
    if 45 <= r <= 65 and r < rp and price < e["50"]:
        pts += 1.5; why.append(f"düşüş trendinde tepkiden dönüş (RSI {r})")
    elif r > 70 and r < rp:
        pts += 1; why.append(f"aşırı alımdan dönüş (RSI {r})")
    elif r < 25:
        pts -= 2; why.append(f"aşırı satım, short geç kalınmış olabilir (RSI {r})")

    if ana["bollinger"]["genislik_yuzdelik"] < 20:
        pts += 1; why.append("Bollinger sıkışması")
    if ana["hacim_orani"] > 1.5:
        pts += 1; why.append(f"hacim artışı x{ana['hacim_orani']}")

    sup = ana["seviyeler"]["destekler"]
    if sup and (1 - sup[0] / price) < ana["atr_%"] / 100:
        pts -= 1.5; why.append("hemen altta destek")
    return round(pts, 2), why


def scan(mode: str = "orta", top: int = 8, symbols: list[str] | None = None,
         directions: tuple[str, ...] = ("long", "short"), min_score: float = 3) -> list[dict]:
    """Her parite için long ve short puanı hesaplar; en iyi adayları (yön bilgisiyle) döndürür."""
    cfg = MODES[mode]
    symbols = symbols or universe()
    results = []
    for sym in symbols:
        try:
            ana = technical.snapshot(market_data.ohlcv(sym, cfg["ana"], limit=250))
            ust = technical.snapshot(market_data.ohlcv(sym, cfg["ust"], limit=250))
        except Exception as exc:  # yeni listelenmiş/veri eksik pariteler atlanır
            log.debug("%s atlandı: %s", sym, exc)
            continue
        for yon in directions:
            pts, why = (score if yon == "long" else score_short)(ana, ust)
            results.append({"sembol": sym, "yon": yon, "puan": pts, "nedenler": why, "ana": ana,
                            "ust_trend": ust["trend_rejimi"]})
    results.sort(key=lambda r: r["puan"], reverse=True)
    log.info("%s modu: %d parite tarandı", mode, len(symbols))
    return [r for r in results if r["puan"] >= min_score][:top]
