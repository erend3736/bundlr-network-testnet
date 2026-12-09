"""Geçmiş veride deneme (backtest): ücretsiz kural planlarını gerçek geçmiş fiyatlarda simüle eder.

Canlı denemeler yavaştır (10 işlem haftalar sürer). Burada bot, aynı kurallarla geçmişte yüzlerce işlem
açıp kapatır ve sonuçlardan OLASILIKLA öğrenir (bkz. stats.py). Üç vade ayrı ayrı denenir:
  kisa: 5 dk grafik, son 14 gün · orta: 1 saatlik grafik, son ~4 ay · uzun: günlük grafik, son ~3 yıl.
  - R değerleri KOMİSYON DÜŞÜLMÜŞ (net) hesaplanır: komisyon / stop mesafesi kadar R eksilir.
  - Ayar karşılaştırması: komşu ayarlar denenir; yeni ayar ancak hem verinin ilk yarısında hem ikinci
    yarısında anlamlı biçimde daha iyiyse benimsenir (tesadüfi uyumu önlemek için).
  - Saat öğrenmesi ve BTC filtresi (yalnız kısa vade): gerçekten (istatistiksel olarak) fark var mı?
Simülasyon canlı takipçinin (tracker.step) aynısını kullanır.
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

SYMBOLS = int(os.getenv("ANALIST_GECMIS_COIN", "12"))
WARMUP = 250
FEE_PCT = 0.1   # Binance vadeli, giriş + çıkış, yaklaşık %
RUN_KEY = "gecmis_deneme_son"
SUMMARY_KEY = "gecmis_deneme_ozet"
HOURS_KEY = "saat_filtresi"
TR = timedelta(hours=3)
BLOCKS = [(0, 4), (4, 8), (8, 12), (12, 16), (16, 20), (20, 24)]  # Türkiye saati 4 saatlik dilimler
TF_MS = {"5m": 300_000, "1h": 3_600_000, "4h": 14_400_000, "1d": 86_400_000, "1w": 604_800_000}

# vade -> ana/üst zaman dilimi, kaç mumluk geçmiş, kaç mumda bir karar, pump avı var mı, kurulum türü adı
MODES = {
    "kisa": {"tf": "5m", "ust": "1h", "bars": 14 * 288, "every": 3, "pump": True, "tur": "anlik"},
    "orta": {"tf": "1h", "ust": "4h", "bars": 120 * 24, "every": 1, "pump": False, "tur": "orta"},
    "uzun": {"tf": "1d", "ust": "1w", "bars": 1000, "every": 1, "pump": False, "tur": "uzun"},
}
MODES["olay"] = {"tf": "5m", "ust": "1h", "bars": 30 * 288, "every": 3, "pump": True, "tur": "anlik",
                 "only_events": True}  # hareketli coinlerde yalnız pump/dump, geri çekilme, dipten alım
SPAN_TEXT = {"kisa": "son 14 gün", "orta": "son 4 ay", "uzun": "son ~3 yıl", "olay": "son 30 gün"}
EVENT_SYMBOLS = int(os.getenv("ANALIST_GECMIS_OLAY_COIN", "30"))
FAIR_SYMBOLS = int(os.getenv("ANALIST_GECMIS_ADIL_COIN", "20"))  # sağlamlık testi için hacme göre coinler
_cache: dict[tuple[str, str], pd.DataFrame] = {}  # tek öğrenme turunda aynı veriyi iki kez indirmemek için


def block_of(hour_tr: int) -> int:
    return hour_tr // 4


def block_name(b: int) -> str:
    a, z = BLOCKS[b]
    return f"{a:02d}:00-{z:02d}:00"


def net_r(r: float, stop_pct: float) -> float:
    """Komisyonu R'den düş: %0,1 komisyon, %2 stop'ta 0,05R demektir."""
    return round(r - FEE_PCT / stop_pct, 3) if stop_pct > 0 else r


# ---------------- veri ----------------

def fetch(symbol: str, timeframe: str, bars: int) -> pd.DataFrame:
    hit = _cache.get((symbol, timeframe))
    if hit is not None and len(hit) >= bars * 0.98:
        return hit.iloc[-bars:]
    df = _fetch(symbol, timeframe, bars)
    _cache[(symbol, timeframe)] = df
    return df


def _fetch(symbol: str, timeframe: str, bars: int) -> pd.DataFrame:
    ms = TF_MS[timeframe]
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


def indicators(df: pd.DataFrame, dfu: pd.DataFrame, ust_tf: str = "1h") -> pd.DataFrame:
    """Bütün indikatörleri bir kerede (vektörel) hesapla: her mum için snapshot'ın karşılığı."""
    c = df["close"]
    out = pd.DataFrame(index=df.index)
    out["fiyat"] = c
    out["e20"], out["e50"], out["e200"] = technical.ema(c, 20), technical.ema(c, 50), technical.ema(c, 200)
    r = technical.rsi(c)
    out["rsi"], out["rsi_prev"] = r, r.shift()
    _, _, hist = technical.macd(c)
    out["h"], out["h_prev"] = hist, hist.shift()
    lo, mid, up = technical.bollinger(c)
    out["bbp"] = ((up - lo) / mid).rolling(WARMUP, min_periods=60).rank(pct=True) * 100
    a = technical.atr(df)
    out["atr"], out["atr_pct"] = a, a / c * 100
    out["vol"] = df["volume"] / df["volume"].rolling(20).mean()
    out["c5"] = (c / c.shift(1) - 1) * 100
    out["c15"] = (c / c.shift(3) - 1) * 100
    out["c7"] = (c / c.shift(7) - 1) * 100
    # Üst zaman dilimi: yalnız KAPANMIŞ mumun EMA50'si (geleceği görmemek için)
    e50u = technical.ema(dfu["close"], 50)
    closed_at = e50u.copy()
    closed_at.index = closed_at.index + pd.Timedelta(milliseconds=TF_MS[ust_tf])
    out["ust_e50"] = closed_at.reindex(out.index, method="ffill")
    out["btc_1s"] = 0.0
    return out


def _levels(df: pd.DataFrame):
    w = 11
    hi, lo = df["high"], df["low"]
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
        "degisim_%": {"1": round(float(row.c5), 2), "7": round(float(row.c7), 2)},
    }
    ust = {"fiyat": price, "ema": {"50": float(row.ust_e50)}}
    pts, why = (scanner.score if yon == "long" else scanner.score_short)(ana, ust)
    return {"sembol": "", "yon": yon, "puan": pts, "nedenler": why, "ana": ana}


def prepare(symbols: list[str], mode: str = "kisa") -> dict:
    """Veriyi indir ve indikatörleri hazırla (bir kez; ayar varyantları aynı veriyi kullanır)."""
    cfg = MODES[mode]
    bars = cfg["bars"] + WARMUP
    ust_bars = int(bars * TF_MS[cfg["tf"]] / TF_MS[cfg["ust"]]) + WARMUP
    btc_1s = None
    if mode == "kisa":
        btc = fetch("BTC/USDT", "5m", bars)
        btc_1s = (btc["close"] / btc["close"].shift(12) - 1) * 100 if len(btc) else None
    data = {}
    for sym in symbols:
        try:
            df = fetch(sym, cfg["tf"], bars)
            dfu = fetch(sym, cfg["ust"], ust_bars)
            if len(df) < WARMUP + 50 or len(dfu) < 60:
                continue
            ind = indicators(df, dfu, cfg["ust"])
            if btc_1s is not None:
                ind["btc_1s"] = btc_1s.reindex(ind.index, method="ffill").fillna(0.0)
            data[sym] = {"df": df, "ind": ind, "lv": _levels(df)}
        except Exception as exc:
            log.warning("geçmiş veri alınamadı %s %s: %s", mode, sym, exc)
    return data


# ---------------- simülasyon ----------------

def _bad(*vals) -> bool:
    return any(isinstance(v, float) and math.isnan(v) for v in vals)


PULLBACK_BARS = 36   # geri çekilme takibi: 3 saat (5 dk mum)
DIP_BARS = 72        # dipten alım takibi: 6 saat
DIP_DROP = 3.0       # takip başladıktan sonra en az % düşüş


def _simulate_trade(s: dict, start: int, highs, lows, closes, times) -> tuple[dict, int]:
    """Planı canlı takipçiyle (tracker.step) mum mum işlet. (son durum, bittiği mum) döner."""
    n, j = len(closes), start
    while j < n:
        kinds = []
        for kind, upd in tracker.step(s, float(highs[j]), float(lows[j]), float(closes[j]), times[j]):
            s = s | upd
            kinds.append(kind)
        # Mum içinde sıra bilinmez: hedef 1'in vurulduğu mumda fiyat girişe de döndüyse temkinli ol,
        # kalan yarıyı başa baş kapanmış say (günlük/saatlik mumlarda iyimser sonuçları önler).
        if "tp1" in kinds and s["durum"] == "aktif":
            e = s["giris_fiyati"]
            back = lows[j] <= e if s["yon"] != "short" else highs[j] >= e
            if back:
                r1 = abs(s["hedef1"] - e) / abs(e - s["stop"])
                s |= {"durum": "kapandi", "sonuc": "tp1_basabas", "r_katsayi": round(0.5 * r1, 2)}
        if s["durum"] in ("kapandi", "iptal"):
            break
        j += 1
    return s, j


def simulate_symbol(sym: str, d: dict, params: dict, mode: str = "kisa", extras: bool = True) -> list[dict]:
    """Canlıdaki gibi: anlık/vade kural planları, pump/dump planları ve (kısa vadede) plan çıkmazsa
    geri çekilme takibi + sert düşüş sonrası dipten alım takibi."""
    from . import watch  # döngüsel içe aktarmayı önlemek için burada

    cfg = MODES[mode]
    df, ind, lv = d["df"], d["ind"], d["lv"]
    highs, lows, closes = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    step = pd.Timedelta(milliseconds=TF_MS[cfg["tf"]])
    times = [(t + step).to_pydatetime() for t in df.index]  # mum kapanış zamanı
    trades, i, n = [], WARMUP, len(df)
    rows = list(ind.itertuples())
    need = params["giris_puani"]
    watches: list[dict] = []  # {"tur", "yon", "alt", "ust", "ref", "bitis"}
    while i < n - 2:
        row = rows[i]
        if _bad(row.ust_e50, row.bbp, row.rsi_prev, row.h_prev):
            i += 1
            continue
        plan, price = None, float(row.fiyat)
        # 1) Bekleyen takipler (geri çekilme / dipten alım)
        watches = [w for w in watches if w["bitis"] > i]
        for w in list(watches):
            if w["tur"] == "cekilme" and w["alt"] <= price <= w["ust"]:
                watches.remove(w)  # bölgeye gelindi: teyit varsa plan, yoksa vazgeç (canlıdaki gibi)
                cand = _cand(row, i, lv, w["yon"])
                plan = pump.plan_from({"sembol": sym, "tur": "cekilme", "fiyat": price}, cand, True, None,
                                      params, tf=cfg["tf"])
            elif w["tur"] == "dip" and (price / w["ref"] - 1) * 100 <= -DIP_DROP:
                cand = _cand(row, i, lv, "long")
                if watch.dip_turned(cand["ana"]) is None:
                    watches.remove(w)
                    plan = pump.plan_from({"sembol": sym, "tur": "dip", "fiyat": price}, cand, True, None,
                                          params, tf=cfg["tf"], min_puan=-99)
            if plan:
                plan["_puan"] = cand["puan"]
                break
        # 2) Pump/dump ya da düzenli karar anı
        if not plan:
            hit = None
            if cfg["pump"] and (abs(row.c5) >= pump.PUMP_5M or abs(row.c15) >= pump.PUMP_15M):
                main = row.c15 if abs(row.c15) >= abs(row.c5) else row.c5
                hit = {"sembol": sym, "tur": "pump" if main > 0 else "dump", "degisim_5dk": round(row.c5, 2),
                       "degisim_15dk": round(row.c15, 2), "fiyat": price}
            elif i % cfg["every"] or cfg.get("only_events"):
                i += 1
                continue
            for yon in (("long",) if hit and hit["tur"] == "pump" else ("short",) if hit else ("long", "short")):
                cand = _cand(row, i, lv, yon)
                if not hit and cand["puan"] < need:
                    continue
                h = hit or {"sembol": sym, "tur": cfg["tur"], "fiyat": price}
                plan = pump.plan_from(h, cand, True, None, params, tf=cfg["tf"])
                if plan:
                    plan["_puan"] = cand["puan"]
                    break
            if hit and not plan and extras:
                move = row.c15 if abs(row.c15) >= abs(row.c5) else row.c5
                base = price / (1 + move / 100)
                span = price - base
                a, b = price - 0.382 * span, price - 0.618 * span
                if not any(w["tur"] == "cekilme" for w in watches):
                    watches.append({"tur": "cekilme", "yon": "long" if hit["tur"] == "pump" else "short",
                                    "alt": min(a, b), "ust": max(a, b), "bitis": i + PULLBACK_BARS})
                if hit["tur"] == "dump" and not any(w["tur"] == "dip" for w in watches):
                    # haber yerine sert düşüş: düşüş başlamadan önceki fiyat referans
                    watches.append({"tur": "dip", "ref": float(closes[max(0, i - 3)]), "bitis": i + DIP_BARS})
        if not plan:
            i += 1
            continue
        s = dict(plan)
        hours = s.pop("_sure_saat")
        s |= {"id": 0, "durum": "bekliyor", "stop_guncel": s["stop"], "tp1_vuruldu": 0,
              "bitis": (times[i] + timedelta(hours=hours)).isoformat()}
        s, j = _simulate_trade(s, i + 1, highs, lows, closes, times)
        if s["durum"] == "kapandi":
            entry = s["giris_fiyati"]
            stop_pct = abs(entry - s["stop"]) / entry * 100
            trades.append({
                "sembol": sym, "yon": s["yon"], "zaman": times[i].isoformat(timespec="minutes"),
                "saat": (times[i] + TR).hour, "r": net_r(float(s["r_katsayi"]), stop_pct),
                "kurulum": s["kurulum"], "puan": s["_puan"],
                "btc_1s": 0.0 if _bad(row.btc_1s) else round(float(row.btc_1s), 2), "sonuc": s["sonuc"],
                "stop_pct": round(stop_pct, 3)})
        watches = []  # işlem sırasında takip yapılmaz (canlıda da açık işlem varken bekler)
        i = j + 1  # aynı coinde aynı anda tek işlem (sonuçlar birbirinden bağımsız kalsın)
    return trades


def run(data: dict, params: dict, mode: str = "kisa") -> list[dict]:
    out = []
    for sym, d in data.items():
        out += simulate_symbol(sym, d, params, mode)
    return out


# ---------------- öğrenme ----------------

VARIANTS = [  # mevcut ayarların komşuları: her biri tek bir şeyi değiştirir
    ("giris_puani", +1), ("giris_puani", +2), ("giris_puani", -1),   # daha seçici / daha az seçici
    ("stop_atr", +0.5), ("stop_atr", -0.5), ("hedef1_r", +0.3), ("hedef1_r", -0.3),
    ("hedef2_r", +0.5), ("hedef2_r", -0.5), ("min_puan", +1), ("sure_saat", "+%25"), ("sure_saat", "-%25"),
    ("min_stop_pct", "+%30"), ("stop_yontemi", "yapi"), ("stop_yontemi", "atr"),
    ("iz_atr", +3), ("iz_atr", -3), ("iz_atr", +1), ("iz_atr", -1),   # iz süren stop aç/kapat/genişlet/daralt
    ("sabit", (1.0, 3.0)), ("sabit", (0.0, 0.0)),   # kullanıcının denemesi: sabit %1 stop / %3 hedef (aç/kapat)
]
FIXED = (1.0, 3.0)   # sabit deneme: stop %, hedef %


def _halves(trades: list[dict]) -> tuple[list[float], list[float]]:
    ts = sorted(trades, key=lambda t: t["zaman"])
    mid = ts[len(ts) // 2]["zaman"] if ts else ""
    return [t["r"] for t in ts if t["zaman"] < mid], [t["r"] for t in ts if t["zaman"] >= mid]


def _variant(base: dict, key: str, step, mode: str) -> dict:
    p = dict(base)
    if key == "sabit":
        p["sabit_stop_pct"], p["sabit_hedef_pct"] = step
    elif key == "stop_yontemi":
        p[key] = step
    elif isinstance(step, str):
        p[key] = base[key] * (1 + float(step.replace("%", "")) / 100)
    else:
        p[key] = base[key] + step
    return rule_params.clamp(p, mode)


def compare_params(data: dict, base: dict, base_trades: list[dict], mode: str = "kisa",
                   min_n: int = 15) -> tuple[dict | None, str]:
    """Komşu ayarları dene; ilk yarıda VE ikinci yarıda anlamlı biçimde daha iyi olan en iyisini seç."""
    b1, b2 = _halves(base_trades)
    best, best_s, best_desc = None, None, ""
    for key, step in VARIANTS:
        p = _variant(base, key, step, mode)
        if p == base:
            continue
        tr = run(data, p, mode)
        n1, n2 = _halves(tr)
        if not (stats.better_than(n1, b1, min_n) and stats.better_than(n2, b2, min_n)):
            continue
        s = stats.summarize([t["r"] for t in tr])
        if best_s is None or s["temkinli"] > best_s["temkinli"]:
            best, best_s = p, s
            best_desc = rule_params.describe_changes(base, p)
    if not best:
        return None, ""
    return best, f"{best_desc} → {stats.describe(best_s)} (iki ayrı dönemde de daha iyi çıktı)"


def fixed_test(data: dict, params: dict, mode: str, base_trades: list[dict],
               turs: tuple[str, ...] | None = None, slip: float = 0.0) -> list[str]:
    """Kullanıcının denemesi: stop hep %1, hedef hep %3 olsaydı? Şimdiki ayarla yan yana (komisyon dahil).
    Sabit stopta 1R = %1, yani ortalama R doğrudan işlem başına % sonuçtur."""
    st, tg = FIXED
    p = params | {"sabit_stop_pct": st, "sabit_hedef_pct": tg}
    pick = (lambda t: t["kurulum"].split("|")[1] in turs) if turs else (lambda t: True)
    tr = [t for t in run(data, p, mode) if pick(t)]
    base = [_slip(t, slip) if slip else t["r"] for t in base_trades if pick(t)]
    rs = [_slip(t, slip) if slip else t["r"] for t in tr]
    if not rs:
        return [f"   🎯 Sabit %{st:g} stop / %{tg:g} hedef denemesi: işlem çıkmadı"]
    s, b = stats.summarize(rs), stats.summarize(base)
    v, _ = stats.verdict(rs, 10)
    won = sum(r > 0 for r in rs)
    if rule_params.fixed(params):
        cmp = "şu an zaten bu ayar kullanılıyor"
    elif stats.better_than(rs, base, 15):
        cmp = f"şimdiki ayardan ({b['ort']:+.2f}R) anlamlı biçimde İYİ"
    elif stats.better_than(base, rs, 15):
        cmp = f"şimdiki ayardan ({b['ort']:+.2f}R) anlamlı biçimde KÖTÜ"
    else:
        cmp = f"şimdiki ayarla ({b['ort']:+.2f}R) arasında anlamlı fark yok"
    extra = f", %{slip:g} kötü dolumla" if slip else ""
    return [f"   🎯 Sabit %{st:g} stop / %{tg:g} hedef denemesi{extra}: {len(rs)} işlemin {won}'i kârla kapandı "
            f"(%{100 * won / len(rs):.0f}; kâr için en az ~%28 gerekir) · 10 işlemde ortalama %{10 * s['ort']:+.1f} "
            f"(kaldıraçsız) {VERDICT_MARK[v].split()[0]} · {cmp}"]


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
    bad = [t["r"] for t in trades if not t["sembol"].startswith("BTC/") and (
        (t["yon"] == "long" and t["btc_1s"] <= -thr) or (t["yon"] == "short" and t["btc_1s"] >= thr))]
    s = stats.summarize(bad)
    if s["n"] < 10:
        return "az_veri", (f"BTC filtresi (%{thr:g}): geçmişte yalnız {s['n']} işlemi etkilerdi; ölçmek için az, "
                           "kitaplardaki kural geçerli kalıyor")
    v, _ = stats.verdict(bad, 10)
    word = {"kotu": "gerçekten zarar ettiriyor → filtre doğru",
            "iyi": "aslında kâr ettirmiş → filtre fazla temkinli olabilir",
            "belirsiz": "sonuç belirsiz (şans payı yüksek), filtreyi koruyorum"}[v]
    return v, f"BTC ters giderken (%{thr:g}+) açılan işlemler: {stats.describe(s)} → {word}"


VERDICT_MARK = {"iyi": "✅", "kotu": "❌ durdurdum", "belirsiz": "➖", "az_veri": "…"}
EVENT_TURS = ("pump", "dump", "cekilme", "dip")


def _set_verdict(kb: KnowledgeBase, tur: str, rs: list[float], changes: list[str]) -> tuple[str, dict]:
    """Stratejinin kararını kaydet; önemli bir değişiklik olduysa (durdurma/yeniden açma/kanıtlanma) not al."""
    v, s = stats.verdict(rs, 10)
    old = kb.setting(f"gecmis_strateji_{tur}")
    kb.set_setting(f"gecmis_strateji_{tur}", v)
    name = STRATEGY_NAME.get(tur, tur)
    if old != v:
        if v == "kotu":
            changes.append(f"❌ {name} stratejisini durdurdum: {stats.describe(s)}")
        elif old == "kotu":
            changes.append(f"↩️ {name} stratejisini yeniden açtım (artık kanıtlanmış zarar yok): {stats.describe(s)}")
        elif v == "iyi":
            changes.append(f"✅ {name} komisyon sonrası kanıtlanmış artı: {stats.describe(s)}")
    return v, s


def learn_mode(kb: KnowledgeBase, data: dict, mode: str, changes: list[str] | None = None,
               with_events: bool = True) -> list[str]:
    changes = changes if changes is not None else []
    params = rule_params.load(kb, mode)
    trades = run(data, params, mode)
    kb.replace_backtest(trades, mode)
    s = stats.summarize([t["r"] for t in trades])
    head = {"kisa": "⚡ Kısa", "orta": "📊 Orta", "uzun": "🗓 Uzun"}[mode]
    lines = [f"{head} vade ({len(data)} coin, {SPAN_TEXT[mode]}): {stats.describe(s)}"]
    min_n = 15 if mode != "uzun" else 8
    new, why = compare_params(data, params, trades, mode, min_n)
    if new:
        rule_params.save(kb, new, f"geçmiş veri denemesi: {why}", "geçmiş veri", mode)
        lines.append(f"   🔧 Ayar değiştirdim: {why}")
        changes.append(f"🔧 {rule_params.MODE_NAME[mode]} ayarı: {why}")
        trades = run(data, new, mode)
        kb.replace_backtest(trades, mode)
    v, _ = stats.verdict([t["r"] for t in trades], 10)
    lines.append("   " + {"iyi": "✅ komisyon sonrası kanıtlanmış artı",
                          "kotu": "❌ komisyon sonrası zarar",
                          "belirsiz": "➖ artı/eksi belli değil (şans payı yüksek)",
                          "az_veri": "… karar için işlem az"}[v])
    kb.set_setting(f"gecmis_karar_{mode}", v)
    try:
        lines += fixed_test(data, rule_params.load(kb, mode), mode, trades,
                            tuple(x for x in STRATEGIES[mode] if not (mode == "kisa" and with_events and x in EVENT_TURS)))
    except Exception as exc:
        log.warning("sabit stop denemesi yapılamadı: %s", exc)
    # Strateji strateji: hangisi gerçekten kazandırıyor? Kanıtlanmış zarar ettireni canlıda durdur.
    groups: dict[str, list[float]] = {}
    for tr in trades:
        groups.setdefault(tr["kurulum"].split("|")[1], []).append(tr["r"])
    for tur in STRATEGIES[mode]:
        if mode == "kisa" and tur in EVENT_TURS and with_events:
            continue  # olay stratejileri daha fazla coinde ayrıca ölçülür (learn_events)
        sv, ss = _set_verdict(kb, tur, groups.get(tur, []), changes)
        if mode == "kisa":
            lines.append(f"   • {STRATEGY_NAME[tur]}: {stats.describe(ss)} {VERDICT_MARK[sv]}")
    if mode != "kisa":
        return lines
    blocked, notes = learn_hours(trades)
    old = json.loads(kb.setting(HOURS_KEY) or "{}").get("engelli", [])
    kb.set_setting(HOURS_KEY, json.dumps({"engelli": blocked, "neden": notes}, ensure_ascii=False))
    if blocked:
        lines.append("   🕐 Bu saatlerde işlem vermeyeceğim (anlamlı fark): " + " · ".join(notes))
    elif old:
        lines.append("   🕐 Saat kısıtını kaldırdım: artık anlamlı bir saat farkı görmüyorum.")
    else:
        lines.append("   🕐 Saatler arasında anlamlı fark yok.")
    if sorted(blocked) != sorted(old):
        changes.append("🕐 " + ("Şu saatlerde işlem vermiyorum: " + ", ".join(block_name(b) for b in blocked)
                               if blocked else "Saat kısıtını kaldırdım."))
    p = rule_params.load(kb, mode)
    v, note = learn_btc(trades, p["btc_filtre_pct"])
    lines.append("   ₿ " + note)
    if v == "iyi":  # filtre kâr ettiren işlemleri engelliyormuş: biraz gevşet (yavaş, sınırlar içinde)
        rule_params.save(kb, p | {"btc_filtre_pct": p["btc_filtre_pct"] + 0.5}, note, "geçmiş veri")
        changes.append(f"₿ BTC filtresini gevşettim: {note}")
    return lines


SLIPS = (0.3, 0.6)   # sağlamlık testi: hızlı harekette ek kayma (giriş + çıkış toplam, %)
RECENT_DAYS = 3      # coinler bugünkü oynaklığa göre seçildi: son günler en çok bu yüzden şişer


def _slip(t: dict, pct: float) -> float:
    sp = t.get("stop_pct") or 0
    return round(t["r"] - pct / sp, 3) if sp > 0 else t["r"]


ROBUST_LABEL = {
    "evet": "✅ Sağlam: kötü dolumda, eski günlerde ve başka coinlerde de artıda kaldı",
    "muhtemelen": "🟢 Büyük ihtimalle sağlam: zorlaştırınca da artıda, bazı testlerde veri az (kanıt eksik, ters kanıt yok)",
    "son_gunler": "🟡 Son günlere bağlı, dikkat: son 3 gün çıkınca kazancın çoğu kayboluyor (son piyasa hareketine dayanıyor)",
    "hayir": "⚠️ Şişmiş olabilir: zorlaştırınca kanıtı kayboluyor, canlı sonuçlara güvenmeden risk alma",
}


def _robust_label(raw: dict, slip: str, old: tuple[str, dict], other: tuple[str, dict] | None) -> str:
    """Az veri 'kanıt yok' demektir, 'ters kanıt' değil: yalnız gerçekten kötüleşen testler cezalandırılır."""
    ov, os_ = old
    if slip != "iyi" or (other and (other[0] == "kotu" or (other[1]["n"] >= 10 and other[1]["ort"] <= 0))):
        return "hayir"
    if ov == "kotu" or (os_["n"] and os_["ort"] < raw["ort"] / 2) or (os_["n"] == 0):
        return "son_gunler"
    if ov == "iyi" and (other is None or other[0] == "iyi"):
        return "evet"
    return "muhtemelen"


def robustness(trades: list[dict], fair: list[dict] | None, nfair: int = 0) -> tuple[list[str], dict]:
    """Pump/dump sonucu şişmiş mi? 1) daha kötü dolum (ek kayma) 2) bugünkü oynaklık etkisi olmayan
    eski günler 3) oynaklığa göre değil hacme göre seçilmiş başka coinler. (satırlar, {tur: etiket})"""
    lines, out = ["   🔬 Sağlamlık testi (pump/dump şişmiş mi?):"], {}
    last = max((t["zaman"] for t in trades), default="")
    cut = (pd.Timestamp(last) - pd.Timedelta(days=RECENT_DAYS)).isoformat(timespec="minutes") if last else ""
    for tur in ("pump", "dump"):
        tt = [t for t in trades if t["kurulum"].split("|")[1] == tur]
        name = STRATEGY_NAME[tur]
        if len(tt) < 5:
            lines.append(f"     {name}: işlem az, test yapılamadı")
            continue
        rv, rs_ = stats.verdict([t["r"] for t in tt], 10)
        slip = "az_veri"
        for pct in SLIPS:
            v, ss = stats.verdict([_slip(t, pct) for t in tt], 10)
            lines.append(f"     {name}, %{pct} daha kötü dolumla: {stats.describe(ss)} {VERDICT_MARK[v].split()[0]}")
            if pct == SLIPS[0]:
                slip = v
        old = stats.verdict([t["r"] for t in tt if t["zaman"] < cut], 10)
        lines.append(f"     {name}, son {RECENT_DAYS} gün hariç: {stats.describe(old[1])} {VERDICT_MARK[old[0]].split()[0]}")
        other = None
        if fair is not None:
            other = stats.verdict([_slip(t, SLIPS[0]) for t in fair if t["kurulum"].split("|")[1] == tur], 10)
            lines.append(f"     {name}, hacme göre seçilmiş başka {nfair} coinde (+%{SLIPS[0]} kayma): "
                         f"{stats.describe(other[1])} {VERDICT_MARK[other[0]].split()[0]}")
        if rv == "iyi":  # yalnız artı görünen strateji etiketlenir
            out[tur] = _robust_label(rs_, slip, old, other)
            lines.append(f"     → {name}: {ROBUST_LABEL[out[tur]]}")
    return lines, out


FUNDING_KEY = "fonlama_filtresi"   # acik | kapali (geçmiş veride kalabalık tarafa girmek daha İYİ çıkarsa kapanır)


def funding_ok(kb: KnowledgeBase) -> bool:
    return kb.setting(FUNDING_KEY) != "kapali"


def funding_at(hist: list[tuple[int, float]], t_ms: int) -> float | None:
    """t anında geçerli (son ödenmiş) fonlama oranı."""
    last = None
    for ts, fr in hist:
        if ts > t_ms:
            break
        last = fr
    return last


def funding_test(kb: KnowledgeBase, trades: list[dict], changes: list[str],
                 hist: dict[str, list[tuple[int, float]]] | None = None) -> list[str]:
    """Pump/dump işlemlerini o andaki fonlama oranına göre ayır: kalabalık tarafa girilenler gerçekten kötü mü?
    hist verilmezse borsadan indirilir (testlerde elle verilir)."""
    tt = [t for t in trades if t["kurulum"].split("|")[1] in ("pump", "dump")]
    if not tt:
        return []
    if hist is None:
        hist = {}
        first = min(pd.Timestamp(t["zaman"]) for t in tt) - pd.Timedelta(hours=9)
        for sym in sorted({t["sembol"] for t in tt}):
            try:
                hist[sym] = market_data.funding_history(sym, int(first.timestamp() * 1000))
            except Exception as exc:
                log.warning("fonlama geçmişi alınamadı %s: %s", sym, exc)
    crowd, rest, unknown = [], [], 0
    for t in tt:
        t_ms = int(pd.Timestamp(t["zaman"]).timestamp() * 1000)
        fr = funding_at(hist.get(t["sembol"]) or [], t_ms)
        if fr is None:
            unknown += 1
            continue
        (crowd if pump.crowded(t["yon"], fr) else rest).append(t["r"])
    lim = pump.FUNDING_MAX
    lines = [f"   💸 Fonlama testi (pump/dump, kalabalık taraf = fonlama %{lim:g}+ aynı yönde):",
             f"     kalabalık tarafa girilen: {stats.describe(stats.summarize(crowd))}",
             f"     diğerleri: {stats.describe(stats.summarize(rest))}"
             + (f" · {unknown} işlemde vadeli yok" if unknown else "")]
    old = kb.setting(FUNDING_KEY) or "acik"
    if stats.worse_than(crowd, rest, 10):
        new, why = "acik", "→ kalabalık tarafa girmek gerçekten zarar ettiriyor: filtre doğru"
    elif stats.better_than(crowd, rest, 10):
        new, why = "kapali", "→ kalabalık tarafa girmek daha iyi çıktı: filtreyi kapattım"
    else:
        new, why = old, "→ fark henüz belli değil (filtre " + ("açık, temkinli" if old == "acik" else "kapalı") + ")"
    lines.append("     " + why)
    if new != old:
        kb.set_setting(FUNDING_KEY, new)
        changes.append("💸 Fonlama filtresi " + ("açıldı" if new == "acik" else "kapandı") + ": " + why[2:])
    return lines


def learn_events(kb: KnowledgeBase, data: dict, changes: list[str], fair: dict | None = None) -> list[str]:
    """Hareketli coinlerde (30 gün) pump/dump, geri çekilme ve dipten alım: daha çok örnek = daha sağlam karar.
    Kısa vade denemesindeki aynı stratejilerin sonuçlarıyla birleştirilir."""
    trades = run(data, rule_params.load(kb, "kisa"), "olay")
    kb.replace_backtest(trades, "olay")
    base = kb.backtest_rows("kisa")
    lines = [f"🎢 Olay stratejileri ({len(data)} hareketli coin, son 30 gün + kısa vade denemesi):"]
    for tur in EVENT_TURS:
        rs = [x["r"] for x in trades if x["kurulum"].split("|")[1] == tur]
        rs += [x["r"] for x in base if x["kurulum"].split("|")[1] == tur]
        if tur == "dip":
            rs += [x["r"] for x in kb.backtest_rows("haber") if x["kurulum"].split("|")[1] == "dip"]
        sv, ss = _set_verdict(kb, tur, rs, changes)
        lines.append(f"   • {STRATEGY_NAME[tur]}: {stats.describe(ss)} {VERDICT_MARK[sv]}")
    try:
        for tur in ("pump", "dump"):
            ln = fixed_test(data, rule_params.load(kb, "kisa"), "olay", trades, (tur,), SLIPS[0])[0]
            lines.append(ln.replace("Sabit", f"{STRATEGY_NAME[tur]}: sabit", 1))
    except Exception as exc:
        log.warning("sabit stop denemesi (olay) yapılamadı: %s", exc)
    fair_trades = run(fair, rule_params.load(kb, "kisa"), "olay") if fair else None
    rl, rv = robustness(trades, fair_trades, len(fair or {}))
    lines += rl
    try:
        lines += funding_test(kb, trades + (fair_trades or []), changes, None if fair is not None else {})
    except Exception as exc:
        log.warning("fonlama testi yapılamadı: %s", exc)
    for tur, lab in rv.items():
        prev = kb.setting(f"gecmis_saglam_{tur}")
        kb.set_setting(f"gecmis_saglam_{tur}", lab)
        if prev and prev != lab:
            changes.append(f"🔬 {STRATEGY_NAME[tur]}: {ROBUST_LABEL[lab]}")
    return lines


# ---------------- geçmiş haberlerle deneme ----------------

NEWS_DAYS = 30
NEWS_MAX_COINS = 20


def _news_events(kb: KnowledgeBase, bases: set[str], now: pd.Timestamp) -> list[dict]:
    """Kayıtlı haberlerden yönü belli olanlar: [{sembol, zaman, yon, baslik}] (aynı coinde 2 saatte bir)."""
    from . import news

    rows = kb.db.execute("SELECT baslik, yayin, alinma FROM haberler").fetchall()
    out, last = [], {}
    for r in rows:
        mood, macro = news.sentiment(r["baslik"] or "")
        if not mood:
            continue
        ts = pd.to_datetime(r["yayin"], utc=True, errors="coerce")
        if pd.isna(ts):
            ts = pd.to_datetime(r["alinma"], utc=True, errors="coerce")
        if pd.isna(ts) or ts < now - pd.Timedelta(days=NEWS_DAYS) or ts > now - pd.Timedelta(hours=6):
            continue
        syms = [f"{b}/USDT" for b in sorted(news.coins_in(r["baslik"], bases))] or (["BTC/USDT"] if macro else [])
        for sym in syms[:2]:
            out.append({"sembol": sym, "zaman": ts, "yon": "short" if mood == "kotu" else "long",
                        "kotu": mood == "kotu", "baslik": r["baslik"]})
    out.sort(key=lambda e: e["zaman"])
    kept = []
    for e in out:
        if e["sembol"] in last and e["zaman"] - last[e["sembol"]] < pd.Timedelta(hours=2):
            continue
        last[e["sembol"]] = e["zaman"]
        kept.append(e)
    return kept


def simulate_news(sym: str, d: dict, events: list[dict], params: dict) -> list[dict]:
    """Her haber için canlıdaki gibi: 2 saat içinde grafik teyit ederse haber yönünde işlem; kötü haberde
    ayrıca 6 saat içinde aşırı düşüş + dönüş olursa dipten alım."""
    from . import watch

    df, ind, lv = d["df"], d["ind"], d["lv"]
    highs, lows, closes = df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy()
    step = pd.Timedelta(minutes=5)
    times = [(x + step).to_pydatetime() for x in df.index]
    rows = list(ind.itertuples())
    idx = df.index
    trades, busy_until = [], -1
    for e in events:
        k0 = int(idx.searchsorted(e["zaman"]))
        if k0 < WARMUP or k0 >= len(df) - 2 or k0 <= busy_until:
            continue
        ref = float(closes[k0 - 1])
        jobs = [(e.get("tur", "haber"), e["yon"], k0 + 24)]
        if e["kotu"]:
            jobs.append(("dip", "long", k0 + 72))
        for tur, yon, until in jobs:
            for k in range(max(k0, busy_until + 1), min(until, len(df) - 2)):
                row = rows[k]
                if _bad(row.ust_e50, row.bbp, row.rsi_prev, row.h_prev):
                    continue
                cand = _cand(row, k, lv, yon)
                if tur != "dip":  # haber / listeleme: fiyat da o yöne dönmüş olmalı
                    c7 = cand["ana"]["degisim_%"]["7"]
                    if (yon == "short" and c7 >= 0) or (yon == "long" and c7 <= 0):
                        continue
                    plan = pump.plan_from({"sembol": sym, "tur": tur, "fiyat": float(row.fiyat)}, cand, True,
                                          None, params)
                else:
                    drop = watch.DIP_MIN_DROP.get(sym, watch.DIP_DEFAULT)
                    if (float(row.fiyat) / ref - 1) * 100 > -drop or watch.dip_turned(cand["ana"]):
                        continue
                    plan = pump.plan_from({"sembol": sym, "tur": "dip", "fiyat": float(row.fiyat)}, cand, True,
                                          None, params, min_puan=-99)
                if not plan:
                    continue
                s = dict(plan)
                hours = s.pop("_sure_saat")
                s |= {"id": 0, "durum": "bekliyor", "stop_guncel": s["stop"], "tp1_vuruldu": 0,
                      "bitis": (times[k] + timedelta(hours=hours)).isoformat()}
                s, j = _simulate_trade(s, k + 1, highs, lows, closes, times)
                if s["durum"] == "kapandi":
                    entry = s["giris_fiyati"]
                    trades.append({
                        "sembol": sym, "yon": s["yon"], "zaman": times[k].isoformat(timespec="minutes"),
                        "saat": (times[k] + TR).hour,
                        "r": net_r(float(s["r_katsayi"]), abs(entry - s["stop"]) / entry * 100),
                        "kurulum": s["kurulum"], "puan": cand["puan"], "btc_1s": 0.0, "sonuc": s["sonuc"]})
                busy_until = j
                break
    return trades


def learn_news(kb: KnowledgeBase, changes: list[str], bases: set[str] | None = None) -> list[str]:
    """Botun kaydettiği gerçek geçmiş haberlerle: haber + teyit ve haber sonrası dipten alım ne kazandırırdı?"""
    now = pd.Timestamp.now(tz="UTC")
    if bases is None:
        bases = {s.split("/")[0] for s in scanner.universe(limit=200)} | {"BTC"}
    events = _news_events(kb, bases, now)
    if not events:
        return ["📰 Geçmiş haberler: yönü belli, coin adı geçen haber yok (bot çalıştıkça birikecek)."]
    by_sym: dict[str, list[dict]] = {}
    for e in events:
        by_sym.setdefault(e["sembol"], []).append(e)
    top = sorted(by_sym, key=lambda s: -len(by_sym[s]))[:NEWS_MAX_COINS]
    params = rule_params.load(kb, "kisa")
    trades = []
    for sym in top:
        start = min(e["zaman"] for e in by_sym[sym])
        bars = int((now - start) / pd.Timedelta(minutes=5)) + WARMUP + 10
        try:
            df, dfu = fetch(sym, "5m", bars), fetch(sym, "1h", bars // 12 + WARMUP)
            if len(df) < WARMUP + 50 or len(dfu) < 60:
                continue
            d = {"df": df, "ind": indicators(df, dfu, "1h"), "lv": _levels(df)}
            trades += simulate_news(sym, d, by_sym[sym], params)
        except Exception as exc:
            log.warning("haber denemesi verisi alınamadı %s: %s", sym, exc)
    kb.replace_backtest(trades, "haber")
    rs = [x["r"] for x in trades if x["kurulum"].split("|")[1] == "haber"]
    sv, ss = _set_verdict(kb, "haber", rs, changes)
    dips = [x["r"] for x in trades if x["kurulum"].split("|")[1] == "dip"]
    return [f"📰 Geçmiş haberler ({len(events)} yönü belli haber, {len(top)} coin, son {NEWS_DAYS} gün):",
            f"   • haber + grafik teyidi: {stats.describe(ss)} {VERDICT_MARK[sv]}",
            f"   • kötü haber sonrası dipten alım: {stats.describe(stats.summarize(dips))} "
            "(dipten alım kararına eklendi)"]


LISTING_DAYS = 60
LISTING_MAX_COINS = 25


def learn_listings(kb: KnowledgeBase, changes: list[str], items: list[dict] | None = None) -> list[str]:
    """Geçmiş Binance listeleme duyuruları: duyurudan sonra 2 saat içinde fiyat yükselip grafik teyit
    etseydi LONG ne kazandırırdı? (Coin duyurudan önce Binance'te işlem görmüyorsa denenemez.)"""
    from . import listing

    now = pd.Timestamp.now(tz="UTC")
    items = listing.history(pages=4, size=50) if items is None else items
    events, by_sym = [], {}
    for it in items:
        ts = pd.Timestamp(it["zaman_ms"], unit="ms", tz="UTC")
        if ts < now - pd.Timedelta(days=LISTING_DAYS) or ts > now - pd.Timedelta(hours=6):
            continue
        for c in it["coinler"][:3]:
            e = {"sembol": f"{c}/USDT", "zaman": ts, "yon": "long", "kotu": False, "tur": "listeleme",
                 "baslik": it["baslik"]}
            events.append(e)
            by_sym.setdefault(e["sembol"], []).append(e)
    if not events:
        return ["📢 Geçmiş listeleme duyuruları: alınamadı ya da son 60 günde yok."]
    params = rule_params.load(kb, "kisa")
    trades, tried = [], 0
    for sym in list(by_sym)[:LISTING_MAX_COINS]:
        start = min(e["zaman"] for e in by_sym[sym])
        bars = int((now - start) / pd.Timedelta(minutes=5)) + WARMUP + 10
        try:
            df = fetch(sym, "5m", bars)
            if len(df) < WARMUP + 50 or df.index[0] > start - pd.Timedelta(minutes=5 * WARMUP):
                continue  # duyurudan önce Binance'te işlem görmüyordu
            dfu = fetch(sym, "1h", bars // 12 + WARMUP)
            if len(dfu) < 60:
                continue
            tried += 1
            d = {"df": df, "ind": indicators(df, dfu, "1h"), "lv": _levels(df)}
            trades += simulate_news(sym, d, sorted(by_sym[sym], key=lambda e: e["zaman"]), params)
        except Exception as exc:
            log.debug("listeleme denemesi verisi yok %s: %s", sym, exc)
    kb.replace_backtest(trades, "listeleme")
    sv, ss = _set_verdict(kb, "listeleme", [t["r"] for t in trades], changes)
    return [f"📢 Geçmiş Binance listeleme duyuruları ({len(events)} duyuru, {tried} coin önceden Binance'teydi, "
            f"son {LISTING_DAYS} gün):",
            f"   • duyuru + grafik teyidiyle long: {stats.describe(ss)} {VERDICT_MARK[sv]}"]


STRATEGIES = {"kisa": ("anlik", "pump", "dump", "cekilme", "dip"), "orta": ("orta",), "uzun": ("uzun",)}
STRATEGY_NAME = {"anlik": "anlık kural", "pump": "pump'ta long", "dump": "dump'ta short",
                 "cekilme": "geri çekilmede giriş", "dip": "sert düşüş sonrası dipten alım",
                 "haber": "haber + grafik teyidi", "orta": "orta vade", "uzun": "uzun vade",
                 "listeleme": "listeleme duyurusu", "trend": "trend takibi"}


def strategy_ok(kb: KnowledgeBase, tur: str) -> bool:
    """Geçmiş veride bu strateji komisyon sonrası KANITLANMIŞ zarar ettirdiyse False (belirsizse devam)."""
    return kb.setting(f"gecmis_strateji_{tur}") != "kotu"


def mode_ok(kb: KnowledgeBase, mode: str) -> bool:
    """Geçmiş veride bu vadenin kural planları komisyon sonrası kanıtlanmış zarar ettiriyorsa False."""
    return kb.setting(f"gecmis_karar_{mode}") != "kotu"


def learn(kb: KnowledgeBase, data: dict | None = None, force: bool = False,
          modes: tuple[str, ...] = ("kisa", "orta", "uzun", "trend", "fonlama", "haber", "listeleme", "olay")) -> tuple[str, list[str]] | None:
    """Geçmiş veride dene ve öğren (günde bir, ücretsiz). (tam özet, önemli değişiklikler) döner.
    Değişiklik listesi boşsa kullanıcıya bir şey söylenmez (sessiz öğrenme); özet /gecmis ile görülür.
    data verilirse yalnız ilk vade için kullanılır (testler için)."""
    last = kb.setting_time(RUN_KEY)
    if not force and last and (pd.Timestamp.now(tz="UTC") - pd.Timestamp(last)).total_seconds() < 20 * 3600:
        return None
    kb.set_setting(RUN_KEY, now_iso())
    _cache.clear()
    lines, changes = ["📼 Geçmiş veride deneme (komisyon dahil, net):"], []
    events = "olay" in modes
    syms: list[str] = []

    def core() -> list[str]:
        if not syms:
            syms.extend(scanner.universe(limit=SYMBOLS))
        return syms

    def one(k: int, mode: str) -> list[str]:
        if mode == "haber":
            return learn_news(kb, changes)
        if mode == "listeleme":
            return learn_listings(kb, changes)
        if mode == "trend":
            from . import trend
            return trend.learn(kb, changes)
        if mode == "fonlama":
            from . import funding
            return funding.learn(kb, changes)
        d = data if (data is not None and k == 0) else None
        if mode == "olay":
            d = d or prepare(scanner.volatile_universe(EVENT_SYMBOLS, exclude=set(core())), "olay")
            if not d:
                return ["olay: veri alınamadı"]
            fair = None
            if data is None:  # oynaklığa göre değil hacme göre seçilmiş başka coinler (seçim etkisi yok)
                try:
                    pool = [x for x in scanner.universe(limit=SYMBOLS + FAIR_SYMBOLS + len(d))[SYMBOLS:]
                            if x not in d][:FAIR_SYMBOLS]
                    fair = prepare(pool, "olay") or None
                except Exception as exc:
                    log.warning("sağlamlık testi verisi alınamadı: %s", exc)
            return learn_events(kb, d, changes, fair)
        d = d or prepare(core(), mode)
        return learn_mode(kb, d, mode, changes, with_events=events) if d else [f"{mode}: veri alınamadı"]

    try:
        for k, mode in enumerate(modes):
            try:  # bir vadenin verisi alınamazsa diğerleri yine denensin
                lines += one(k, mode)
            except Exception as exc:
                log.exception("geçmiş veri denemesi (%s) hatası", mode)
                lines.append(f"{mode}: deneme yapılamadı ({str(exc)[:60]})")
    finally:
        _cache.clear()
    text = "\n".join(lines)
    kb.set_setting(SUMMARY_KEY, text)
    kb.add_note("gecmis_deneme", text + ("\nDeğişiklikler: " + " | ".join(changes) if changes else ""),
                baslik="Geçmiş veride deneme", kaynak="backtest")
    return text, changes
