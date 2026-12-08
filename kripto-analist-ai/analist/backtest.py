"""Geçmiş veride deneme (backtest): ücretsiz kural planlarını son haftaların gerçek fiyatlarında simüle eder.

Canlı denemeler yavaştır (10 işlem haftalar sürer). Burada bot, aynı kurallarla geçmişte yüzlerce işlem
açıp kapatır ve sonuçlardan OLASILIKLA öğrenir (bkz. stats.py):
  - Ayar karşılaştırması: mevcut ayarlar ile birkaç komşu ayar denenir; yeni ayar ancak hem verinin ilk
    yarısında hem ikinci yarısında anlamlı biçimde daha iyiyse benimsenir (tesadüfi uyumu önlemek için).
  - Saat öğrenmesi: belli saatlerde gerçekten (istatistiksel olarak) zarar ediyorsa o saatleri kapatır.
  - BTC filtresi: BTC sert düşerken altcoin long'u (yükselirken short'u) gerçekten kötü mü, ölçer.
Simülasyon canlı takipçinin (tracker.step) aynısını kullanır; sonuçlar canlıdakiyle aynı kurallarla hesaplanır.
"""
from __future__ import annotations

import bisect
import json
import logging
import math
import os
import time
from datetime import timedelta

import numpy as np
import pandas as pd

from . import market_data, pump, rule_params, scanner, stats, technical, tracker
from .knowledge import KnowledgeBase, now_iso

log = logging.getLogger("analist.backtest")

DAYS = int(os.getenv("ANALIST_GECMIS_GUN", "14"))
SYMBOLS = int(os.getenv("ANALIST_GECMIS_COIN", "12"))
EVAL_EVERY = 3          # 15 dakikada bir karar anı (5 dk mumlarda)
WARMUP = 250
INSTANT_MIN = float(os.getenv("ANALIST_ANLIK_ESIK", "6"))  # canlıdaki anlık kural planı eşiği
RUN_KEY = "gecmis_deneme_son"
SUMMARY_KEY = "gecmis_deneme_ozet"
HOURS_KEY = "saat_filtresi"
TR = timedelta(hours=3)
BLOCKS = [(0, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 24)]  # Türkiye saati 4 saatlik dilimler


def block_of(hour_tr: int) -> int:
    return hour_tr // 4


def block_name(b: int) -> str:
    a, z = BLOCKS[b]
    return f"{a:02d}:00-{z:02d}:00"


# ---------------- veri ----------------

def fetch(symbol: str, timeframe: str, bars: int) -> pd.DataFrame:
    ms = {"5m": 300_000, "1h": 3_600_000}[timeframe]
    since = int(time.time() * 1000) - bars * ms
    parts = []
    while True:
        df = market_data.ohlcv(symbol, timeframe, limit=1000, since_ms=since)
        if not len(df):
            break
        parts.append(df)
        last = int(df.index[-1].timestamp() * 1000)
        if len(df) < 1000 or last + ms >= time.time() * 1000:
            break
        since = last + ms
    if not parts:
        return pd.DataFrame()
    out = pd.concat(parts)
    return out[~out.index.duplicated(keep="last")].sort_index()


def indicators(df5: pd.DataFrame, df1h: pd.DataFrame) -> pd.DataFrame:
    """Bütün indikatörleri bir kerede (vektörel) hesapla: her mum için snapshot'ın karşılığı."""
    c = df5["close"]
    out = pd.DataFrame(index=df5.index)
    out["fiyat"] = c
    out["e20"], out["e50"], out["e200"] = technical.ema(c, 20), technical.ema(c, 50), technical.ema(c, 200)
    r = technical.rsi(c)
    out["rsi"], out["rsi_prev"] = r, r.shift()
    _, _, hist = technical.macd(c)
    out["h"], out["h_prev"] = hist, hist.shift()
    lo, mid, up = technical.bollinger(c)
    out["bbp"] = ((up - lo) / mid).rolling(WARMUP, min_periods=60).rank(pct=True) * 100
    a = technical.atr(df5)
    out["atr"], out["atr_pct"] = a, a / c * 100
    out["vol"] = df5["volume"] / df5["volume"].rolling(20).mean()
    out["c5"] = (c / c.shift(1) - 1) * 100
    out["c15"] = (c / c.shift(3) - 1) * 100
    # Üst zaman dilimi: yalnız KAPANMIŞ 1 saatlik mumun EMA50'si (geleceği görmemek için)
    e50h = technical.ema(df1h["close"], 50)
    closed_at = e50h.copy()
    closed_at.index = closed_at.index + pd.Timedelta(hours=1)
    out["ust_e50"] = closed_at.reindex(out.index, method="ffill")
    return out


def _levels(df5: pd.DataFrame):
    w = 11
    hi, lo = df5["high"], df5["low"]
    peaks = np.flatnonzero((hi == hi.rolling(w, center=True).max()).to_numpy())
    troughs = np.flatnonzero((lo == lo.rolling(w, center=True).min()).to_numpy())
    return peaks, troughs, hi.to_numpy(), lo.to_numpy()


def _cand(row, i: int, lv, yon: str) -> dict:
    peaks, troughs, hi, lo = lv
    price = float(row.fiyat)

    def window(idx):
        a, b = bisect.bisect_left(idx, i - WARMUP), bisect.bisect_right(idx, i - 5)
        return idx[a:b]
    res = sorted({float(hi[j]) for j in window(peaks) if hi[j] > price})[:3]
    sup = sorted({float(lo[j]) for j in window(troughs) if lo[j] < price}, reverse=True)[:3]
    ana = {
        "fiyat": price, "ema": {"20": row.e20, "50": row.e50, "200": row.e200},
        "rsi14": round(float(row.rsi), 2), "rsi14_onceki": round(float(row.rsi_prev), 2),
        "macd": {"histogram": float(row.h), "histogram_onceki": float(row.h_prev)},
        "bollinger": {"genislik_yuzdelik": float(row.bbp)}, "hacim_orani": round(float(row.vol), 2),
        "seviyeler": {"direncler": res, "destekler": sup}, "atr_%": float(row.atr_pct), "atr14": float(row.atr),
    }
    ust = {"fiyat": price, "ema": {"50": float(row.ust_e50)}}
    pts, why = (scanner.score if yon == "long" else scanner.score_short)(ana, ust)
    return {"sembol": "", "yon": yon, "puan": pts, "nedenler": why, "ana": ana}


def prepare(symbols: list[str], days: int = DAYS) -> dict:
    """Veriyi indir ve indikatörleri hazırla (bir kez; ayar varyantları aynı veriyi kullanır)."""
    bars5 = days * 288 + WARMUP
    btc = fetch("BTC/USDT", "5m", bars5)
    btc_1s = (btc["close"] / btc["close"].shift(12) - 1) * 100 if len(btc) else pd.Series(dtype=float)
    data = {}
    for sym in symbols:
        try:
            df5 = fetch(sym, "5m", bars5)
            df1h = fetch(sym, "1h", days * 24 + WARMUP)
            if len(df5) < WARMUP + 100 or len(df1h) < 60:
                continue
            ind = indicators(df5, df1h)
            ind["btc_1s"] = btc_1s.reindex(ind.index, method="ffill") if len(btc_1s) else 0.0
            data[sym] = {"df": df5, "ind": ind, "lv": _levels(df5)}
        except Exception as exc:
            log.warning("geçmiş veri alınamadı %s: %s", sym, exc)
    return data


# ---------------- simülasyon ----------------

def simulate_symbol(sym: str, d: dict, params: dict) -> list[dict]:
    df, ind, lv = d["df"], d["ind"], d["lv"]
    highs, lows, closes = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    times = [t.to_pydatetime() + timedelta(minutes=5) for t in df.index]  # mum kapanış zamanı
    trades, i, n = [], WARMUP, len(df)
    rows = list(ind.itertuples())
    while i < n - 2:
        row = rows[i]
        if any(isinstance(v, float) and math.isnan(v) for v in (row.ust_e50, row.bbp, row.rsi_prev, row.h_prev)):
            i += 1
            continue
        c5, c15 = row.c5, row.c15
        hit = None
        if abs(c5) >= pump.PUMP_5M or abs(c15) >= pump.PUMP_15M:
            main = c15 if abs(c15) >= abs(c5) else c5
            hit = {"sembol": sym, "tur": "pump" if main > 0 else "dump", "degisim_5dk": round(c5, 2),
                   "degisim_15dk": round(c15, 2), "fiyat": float(row.fiyat)}
        elif i % EVAL_EVERY:
            i += 1
            continue
        plan = None
        for yon in (("long",) if hit and hit["tur"] == "pump" else ("short",) if hit else ("long", "short")):
            cand = _cand(row, i, lv, yon)
            if not hit and cand["puan"] < INSTANT_MIN:
                continue
            h = hit or {"sembol": sym, "tur": "anlik", "fiyat": float(row.fiyat)}
            plan = pump.plan_from(h, cand, True, None, params)
            if plan:
                plan["_puan"] = cand["puan"]
                break
        if not plan:
            i += 1
            continue
        s = dict(plan)
        hours = s.pop("_sure_saat")
        s |= {"id": 0, "durum": "bekliyor", "stop_guncel": s["stop"], "tp1_vuruldu": 0,
              "bitis": (times[i] + timedelta(hours=hours)).isoformat()}
        j, res = i + 1, None
        while j < n:
            for kind, upd in tracker.step(s, float(highs[j]), float(lows[j]), float(closes[j]), times[j]):
                s = s | upd
            if s["durum"] in ("kapandi", "iptal"):
                break
            j += 1
        if s["durum"] == "kapandi":
            t_tr = times[i] + TR
            res = {"sembol": sym, "yon": s["yon"], "zaman": times[i].isoformat(timespec="minutes"),
                   "saat": t_tr.hour, "r": float(s["r_katsayi"]), "kurulum": s["kurulum"],
                   "puan": s["_puan"], "btc_1s": round(float(row.btc_1s), 2) if row.btc_1s == row.btc_1s else 0.0,
                   "sonuc": s["sonuc"]}
            trades.append(res)
        i = j + 1  # aynı coinde aynı anda tek işlem (sonuçlar birbirinden bağımsız kalsın)
    return trades


def run(data: dict, params: dict) -> list[dict]:
    out = []
    for sym, d in data.items():
        out += simulate_symbol(sym, d, params)
    return out


# ---------------- öğrenme ----------------

VARIANTS = [  # mevcut ayarların komşuları: her biri tek bir şeyi değiştirir
    ("stop_atr", +0.5), ("stop_atr", -0.5), ("hedef1_r", +0.3), ("hedef1_r", -0.3),
    ("hedef2_r", +0.5), ("hedef2_r", -0.5), ("min_puan", +1), ("sure_saat", +1), ("sure_saat", -1),
    ("stop_yontemi", "yapi"),
]


def _halves(trades: list[dict]) -> tuple[list[float], list[float]]:
    ts = sorted(trades, key=lambda t: t["zaman"])
    mid = ts[len(ts) // 2]["zaman"] if ts else ""
    return [t["r"] for t in ts if t["zaman"] < mid], [t["r"] for t in ts if t["zaman"] >= mid]


def compare_params(data: dict, base: dict, base_trades: list[dict]) -> tuple[dict | None, str]:
    """Komşu ayarları dene; ilk yarıda VE ikinci yarıda anlamlı biçimde daha iyi olan en iyisini seç."""
    b1, b2 = _halves(base_trades)
    best, best_s, best_desc = None, None, ""
    for key, step in VARIANTS:
        p = dict(base)
        if key == "stop_yontemi":
            if base["stop_yontemi"] == step:
                continue
            p[key] = step
        else:
            p[key] = base[key] + step
        p = rule_params.clamp(p)
        if p == base:
            continue
        tr = run(data, p)
        n1, n2 = _halves(tr)
        if not (stats.better_than(n1, b1, 15) and stats.better_than(n2, b2, 15)):
            continue
        s = stats.summarize([t["r"] for t in tr])
        if best_s is None or s["temkinli"] > best_s["temkinli"]:
            best, best_s = p, s
            best_desc = rule_params.describe_changes(base, p)
    if not best:
        return None, ""
    return best, f"{best_desc} → {stats.describe(best_s)} (iki ayrı dönemde de daha iyi çıktı)"


def learn_hours(trades: list[dict]) -> tuple[list[int], list[str]]:
    """Hangi saat dilimlerinde gerçekten (anlamlı biçimde) zarar ediliyor?"""
    blocked, notes = [], []
    for b in range(len(BLOCKS)):
        g = [t["r"] for t in trades if block_of(t["saat"]) == b]
        rest = [t["r"] for t in trades if block_of(t["saat"]) != b]
        if stats.worse_than(g, rest, 20):
            s = stats.summarize(g)
            blocked.append(b)
            notes.append(f"{block_name(b)}: {stats.describe(s)}; diğer saatler {stats.summarize(rest)['ort']:+.2f}R")
    return blocked, notes


def learn_btc(trades: list[dict], thr: float) -> tuple[str, str]:
    """BTC filtresi gerçekten işe yarıyor mu? (filtrenin engelleyeceği işlemler gerçekten kötü mü)"""
    bad = [t["r"] for t in trades if (t["yon"] == "long" and t["btc_1s"] <= -thr and not t["sembol"].startswith("BTC/"))
           or (t["yon"] == "short" and t["btc_1s"] >= thr and not t["sembol"].startswith("BTC/"))]
    s = stats.summarize(bad)
    if s["n"] < 10:
        return "az_veri", (f"BTC filtresi (%{thr:g}): geçmişte yalnız {s['n']} işlemi etkilerdi; ölçmek için az, "
                           "kitaplardaki kural geçerli kalıyor")
    v, _ = stats.verdict(bad, 10)
    word = {"kotu": "gerçekten zarar ettiriyor → filtre doğru",
            "iyi": "aslında kâr ettirmiş → filtre fazla temkinli olabilir",
            "belirsiz": "sonuç belirsiz (şans payı yüksek)"}[v]
    return v, f"BTC ters giderken (%{thr:g}+) açılan işlemler: {stats.describe(s)} → {word}"


def learn(kb: KnowledgeBase, data: dict | None = None, force: bool = False) -> str | None:
    """Geçmiş veride dene ve öğren (günde bir, ücretsiz). Kullanıcıya gidecek kısa özet döner."""
    last = kb.setting_time(RUN_KEY)
    if not force and last and (pd.Timestamp.now(tz="UTC") - pd.Timestamp(last)).total_seconds() < 20 * 3600:
        return None
    kb.set_setting(RUN_KEY, now_iso())
    if data is None:
        data = prepare(scanner.universe(limit=SYMBOLS))
    if not data:
        return None
    params = rule_params.load(kb)
    trades = run(data, params)
    kb.replace_backtest(trades)
    s = stats.summarize([t["r"] for t in trades])
    lines = [f"📼 Geçmiş veride deneme ({len(data)} coin, son {DAYS} gün, mevcut ayarlarım): {stats.describe(s)}"]

    new, why = compare_params(data, params, trades)
    if new:
        rule_params.save(kb, new, f"geçmiş veri denemesi: {why}", "geçmiş veri")
        lines.append(f"🔧 Ayar değiştirdim: {why}")
        trades = run(data, new)
        kb.replace_backtest(trades)
    else:
        lines.append("🔧 Ayar değiştirmedim: hiçbir komşu ayar iki ayrı dönemde de anlamlı biçimde daha iyi değildi.")

    blocked, notes = learn_hours(trades)
    old = json.loads(kb.setting(HOURS_KEY) or "{}").get("engelli", [])
    kb.set_setting(HOURS_KEY, json.dumps({"engelli": blocked, "neden": notes}, ensure_ascii=False))
    if blocked:
        lines.append("🕐 Bu saatlerde işlem vermeyeceğim (tesadüf değil, anlamlı fark): " + " · ".join(notes))
    elif old:
        lines.append("🕐 Saat kısıtını kaldırdım: artık anlamlı bir saat farkı görmüyorum.")
    else:
        lines.append("🕐 Saatler arasında anlamlı fark yok; saat kısıtı koymuyorum.")
    p = rule_params.load(kb)
    v, note = learn_btc(trades, p["btc_filtre_pct"])
    lines.append("₿ " + note)
    if v == "iyi":  # filtre kâr ettiren işlemleri engelliyormuş: biraz gevşet (yavaş, sınırlar içinde)
        rule_params.save(kb, p | {"btc_filtre_pct": p["btc_filtre_pct"] + 0.5}, note, "geçmiş veri")
    text = "\n".join(lines)
    kb.set_setting(SUMMARY_KEY, text)
    kb.add_note("gecmis_deneme", text, baslik="Geçmiş veride deneme", kaynak="backtest")
    return text
