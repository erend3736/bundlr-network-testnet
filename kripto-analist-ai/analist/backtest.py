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
SPAN_TEXT = {"kisa": "son 14 gün", "orta": "son 4 ay", "uzun": "son ~3 yıl"}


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
            elif i % cfg["every"]:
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
                "btc_1s": 0.0 if _bad(row.btc_1s) else round(float(row.btc_1s), 2), "sonuc": s["sonuc"]})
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
]


def _halves(trades: list[dict]) -> tuple[list[float], list[float]]:
    ts = sorted(trades, key=lambda t: t["zaman"])
    mid = ts[len(ts) // 2]["zaman"] if ts else ""
    return [t["r"] for t in ts if t["zaman"] < mid], [t["r"] for t in ts if t["zaman"] >= mid]


def _variant(base: dict, key: str, step, mode: str) -> dict:
    p = dict(base)
    if key == "stop_yontemi":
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


def learn_mode(kb: KnowledgeBase, data: dict, mode: str) -> list[str]:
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
        trades = run(data, new, mode)
        kb.replace_backtest(trades, mode)
    v, _ = stats.verdict([t["r"] for t in trades], 10)
    lines.append("   " + {"iyi": "✅ komisyon sonrası kanıtlanmış artı",
                          "kotu": "❌ komisyon sonrası zarar",
                          "belirsiz": "➖ artı/eksi belli değil (şans payı yüksek)",
                          "az_veri": "… karar için işlem az"}[v])
    kb.set_setting(f"gecmis_karar_{mode}", v)
    # Strateji strateji: hangisi gerçekten kazandırıyor? Kanıtlanmış zarar ettireni canlıda durdur.
    groups: dict[str, list[float]] = {}
    for t in trades:
        groups.setdefault(t["kurulum"].split("|")[1], []).append(t["r"])
    for tur in STRATEGIES[mode]:
        rs = groups.get(tur, [])
        sv, ss = stats.verdict(rs, 10)
        kb.set_setting(f"gecmis_strateji_{tur}", sv)
        if mode == "kisa":
            mark = {"iyi": "✅", "kotu": "❌ durdurdum", "belirsiz": "➖", "az_veri": "…"}[sv]
            lines.append(f"   • {STRATEGY_NAME[tur]}: {stats.describe(ss)} {mark}")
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
    p = rule_params.load(kb, mode)
    v, note = learn_btc(trades, p["btc_filtre_pct"])
    lines.append("   ₿ " + note)
    if v == "iyi":  # filtre kâr ettiren işlemleri engelliyormuş: biraz gevşet (yavaş, sınırlar içinde)
        rule_params.save(kb, p | {"btc_filtre_pct": p["btc_filtre_pct"] + 0.5}, note, "geçmiş veri")
    return lines


STRATEGIES = {"kisa": ("anlik", "pump", "dump", "cekilme", "dip"), "orta": ("orta",), "uzun": ("uzun",)}
STRATEGY_NAME = {"anlik": "anlık kural", "pump": "pump'ta long", "dump": "dump'ta short",
                 "cekilme": "geri çekilmede giriş", "dip": "sert düşüş sonrası dipten alım",
                 "orta": "orta vade", "uzun": "uzun vade"}


def strategy_ok(kb: KnowledgeBase, tur: str) -> bool:
    """Geçmiş veride bu strateji komisyon sonrası KANITLANMIŞ zarar ettirdiyse False (belirsizse devam)."""
    return kb.setting(f"gecmis_strateji_{tur}") != "kotu"


def mode_ok(kb: KnowledgeBase, mode: str) -> bool:
    """Geçmiş veride bu vadenin kural planları komisyon sonrası kanıtlanmış zarar ettiriyorsa False."""
    return kb.setting(f"gecmis_karar_{mode}") != "kotu"


def learn(kb: KnowledgeBase, data: dict | None = None, force: bool = False,
          modes: tuple[str, ...] = ("kisa", "orta", "uzun")) -> str | None:
    """Geçmiş veride dene ve öğren (günde bir, ücretsiz). Kullanıcıya gidecek kısa özet döner.
    data verilirse yalnız ilk vade için kullanılır (testler için)."""
    last = kb.setting_time(RUN_KEY)
    if not force and last and (pd.Timestamp.now(tz="UTC") - pd.Timestamp(last)).total_seconds() < 20 * 3600:
        return None
    kb.set_setting(RUN_KEY, now_iso())
    lines = ["📼 Geçmiş veride deneme (komisyon dahil, net):"]
    symbols = None
    for k, mode in enumerate(modes):
        d = data if (data is not None and k == 0) else None
        if d is None:
            symbols = symbols or scanner.universe(limit=SYMBOLS)
            d = prepare(symbols, mode)
        if not d:
            lines.append(f"{mode}: veri alınamadı")
            continue
        lines += learn_mode(kb, d, mode)
    text = "\n".join(lines)
    kb.set_setting(SUMMARY_KEY, text)
    kb.add_note("gecmis_deneme", text, baslik="Geçmiş veride deneme", kaynak="backtest")
    return text
