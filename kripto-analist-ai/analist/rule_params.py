"""Ücretsiz kural planlarının ayarları: bot bunları kendisi öğrenir.

İki öğrenme yolu:
1. Claude (kredi varken, günde bir): kitap dersleri + kural defteri + deneme sonuçlarına bakıp ayarlara karar verir
   (learning.tune_rule_params).
2. Kredisiz (her öğrenme turunda): stop olan işlemlerden sonra fiyat hedefe gittiyse "stop dardı" sayılır;
   bu sık oluyorsa stop kendiliğinden genişletilir, hiç olmuyorsa ve zararlar büyükse daraltılır.

Ayarlar yalnızca GÜVENLİK SINIRLARI içinde değişebilir (BOUNDS). Kararı bot verir, sınırları kod korur.
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from . import market_data
from .knowledge import KnowledgeBase, now_iso

DEFAULTS = {
    "stop_yontemi": "atr",      # atr: dalgalanmaya göre · yapi: en yakın destek/direncin ötesine
    "stop_atr": 2.5,            # atr yönteminde stop mesafesi (5 dk ATR katı); yapi'da tampon olarak 0.5x kullanılır
    "min_stop_pct": 1.2,        # stop girişten en az bu kadar % uzak
    "max_stop_pct": 5.0,        # bundan uzak stop gerekiyorsa plan verme
    "giris_yakin_atr": 0.5,     # giriş bölgesinin fiyata yakın ucu (ATR)
    "giris_uzak_atr": 1.5,      # giriş bölgesinin uzak ucu (ATR)
    "hedef1_r": 1.2,
    "hedef2_r": 2.2,
    "min_puan": 4.0,            # pump/geri çekilme planlarında kural puanı bunun altındaysa plan yok
    "giris_puani": 6.0,         # taramadan gelen (anlık/orta/uzun) adaylarda en düşük puan: seçicilik
    "long_max_rsi": 85.0,       # RSI bunun üstündeyse long planı yok (aşırı ısınma)
    "short_min_rsi": 15.0,      # RSI bunun altındaysa short planı yok
    "sure_saat": 3.0,
    "max_kaldirac": 2.0,
    "btc_filtre_pct": 1.0,      # BTC son 1 saatte bu kadar % düştüyse altcoin long yok (yükseldiyse short yok)
    "iz_atr": 0.0,              # >0: hedef 1'den sonra kalan yarı iz süren stop'la (bu kadar ATR geriden) taşınır,
                                #     büyük hareketler (%20-30) yakalanabilsin; 0 = sabit hedef 2
    "sabit_stop_pct": 0.0,      # >0: stop her zaman girişten bu kadar % (ATR yerine); 0 = kapalı
    "sabit_hedef_pct": 0.0,     # sabit stop açıkken: tamamı bu % kârda kapanır (kısmi kapanış yok)
}

# Güvenlik sınırları: bot bu aralıkların dışına çıkamaz
BOUNDS = {
    "stop_atr": (1.5, 5.0), "min_stop_pct": (0.8, 4.0), "max_stop_pct": (2.0, 8.0),
    "giris_yakin_atr": (0.0, 2.0), "giris_uzak_atr": (0.5, 3.0),
    "hedef1_r": (0.8, 2.5), "hedef2_r": (1.5, 5.0), "min_puan": (3.0, 9.0), "giris_puani": (6.0, 10.0),
    "long_max_rsi": (60.0, 95.0), "short_min_rsi": (5.0, 40.0), "sure_saat": (1.0, 6.0),
    "max_kaldirac": (1.0, 3.0), "btc_filtre_pct": (0.5, 3.0), "iz_atr": (0.0, 6.0),
    "sabit_stop_pct": (0.0, 3.0), "sabit_hedef_pct": (0.0, 10.0),
}
METHODS = {"atr", "yapi"}
KEY = "kural_parametreleri"

# Vadeye göre başlangıç ayarları ve sınırlar (kisa: 5 dk grafik, orta: 1 saatlik, uzun: günlük).
# Her vadenin ayarı ayrı öğrenilir; kisa'nın anahtarı eski sürümlerle uyumlu kalır.
MODES = ("kisa", "orta", "uzun")
MODE_DEFAULTS = {
    "kisa": {},
    "orta": {"stop_atr": 2.0, "min_stop_pct": 1.5, "max_stop_pct": 8.0, "giris_yakin_atr": 0.3,
             "giris_uzak_atr": 1.0, "sure_saat": 48.0, "max_kaldirac": 2.0, "iz_atr": 3.0},
    "uzun": {"stop_atr": 2.0, "min_stop_pct": 4.0, "max_stop_pct": 20.0, "giris_yakin_atr": 0.2,
             "giris_uzak_atr": 0.8, "sure_saat": 336.0, "max_kaldirac": 1.0},
}
MODE_BOUNDS = {
    "kisa": {},
    "orta": {"min_stop_pct": (0.8, 5.0), "max_stop_pct": (3.0, 12.0), "sure_saat": (12.0, 120.0)},
    "uzun": {"min_stop_pct": (2.0, 10.0), "max_stop_pct": (8.0, 30.0), "sure_saat": (72.0, 720.0),
             "max_kaldirac": (1.0, 2.0)},
}
TIMEFRAME = {"kisa": "5m", "orta": "1h", "uzun": "1d"}
MODE_NAME = {"kisa": "kısa (1-6 saat)", "orta": "orta (1-5 gün)", "uzun": "uzun (1-4 hafta)"}


def defaults(mode: str = "kisa") -> dict:
    return DEFAULTS | MODE_DEFAULTS.get(mode, {})


def bounds(mode: str = "kisa") -> dict:
    return BOUNDS | MODE_BOUNDS.get(mode, {})


def key(mode: str = "kisa") -> str:
    return KEY if mode == "kisa" else f"{KEY}_{mode}"

ERKEN_STOP_ORANI_GENISLET = 0.5   # stop'ların yarısından fazlası sonradan hedefe gittiyse stop dar
ERKEN_STOP_ORANI_DARALT = 0.15
MIN_REVIEWED = 5


def clamp(p: dict, mode: str = "kisa") -> dict:
    out, bd = defaults(mode), bounds(mode)
    for k, v in (p or {}).items():
        if k not in DEFAULTS:
            continue
        if k == "stop_yontemi":
            out[k] = v if v in METHODS else DEFAULTS[k]
            continue
        try:
            v = float(v)
        except (TypeError, ValueError):
            continue
        lo, hi = bd[k]
        out[k] = round(min(hi, max(lo, v)), 3)
    if out["giris_uzak_atr"] <= out["giris_yakin_atr"]:
        out["giris_uzak_atr"] = min(bd["giris_uzak_atr"][1], out["giris_yakin_atr"] + 0.5)
    if out["hedef2_r"] <= out["hedef1_r"]:
        out["hedef2_r"] = min(bd["hedef2_r"][1], out["hedef1_r"] + 0.8)
    if out["max_stop_pct"] <= out["min_stop_pct"]:
        out["max_stop_pct"] = min(bd["max_stop_pct"][1], out["min_stop_pct"] * 2)
    return out


def load(kb: KnowledgeBase, mode: str = "kisa") -> dict:
    raw = kb.setting(key(mode))
    return clamp(json.loads(raw), mode) if raw else defaults(mode)


def save(kb: KnowledgeBase, params: dict, why: str, source: str, mode: str = "kisa") -> dict:
    """Ayarları kaydeder ve değişikliği (nedeniyle) tecrübe defterine yazar."""
    old, new = load(kb, mode), clamp(params, mode)
    kb.set_setting(key(mode), json.dumps(new, ensure_ascii=False))
    diff = describe_changes(old, new)
    if diff:
        label = "" if mode == "kisa" else f" · {MODE_NAME[mode]}"
        kb.add_note("ayar_degisikligi", f"{diff}\nNeden: {why}", baslik=f"Kural ayarları ({source}{label})",
                    kaynak=source)
    return new


LABELS = {
    "stop_yontemi": "stop yöntemi", "stop_atr": "stop (ATR)", "min_stop_pct": "en dar stop %",
    "max_stop_pct": "en geniş stop %", "giris_yakin_atr": "giriş yakın (ATR)", "giris_uzak_atr": "giriş uzak (ATR)",
    "hedef1_r": "hedef 1 (R)", "hedef2_r": "hedef 2 (R)", "min_puan": "en düşük puan (pump)",
    "giris_puani": "seçicilik (en düşük tarama puanı)",
    "long_max_rsi": "long için en yüksek RSI", "short_min_rsi": "short için en düşük RSI",
    "sure_saat": "süre (saat)", "max_kaldirac": "en fazla kaldıraç", "btc_filtre_pct": "BTC filtresi %",
    "iz_atr": "iz süren stop (ATR, 0=kapalı)",
    "sabit_stop_pct": "sabit stop % (0=kapalı)", "sabit_hedef_pct": "sabit hedef %",
}


def describe_changes(old: dict, new: dict) -> str:
    return " · ".join(f"{LABELS[k]}: {old[k]} → {new[k]}" for k in DEFAULTS if old.get(k) != new.get(k))


def describe(p: dict) -> str:
    stop = ("en yakın destek/direncin ötesi" if p["stop_yontemi"] == "yapi" else f"{p['stop_atr']:g} ATR")
    return (f"Stop: {stop} (en az %{p['min_stop_pct']:g}, en fazla %{p['max_stop_pct']:g}) · "
            f"Hedef {p['hedef1_r']:g}R / {p['hedef2_r']:g}R · Giriş {p['giris_yakin_atr']:g}-{p['giris_uzak_atr']:g} ATR geride · "
            f"Tarama puanı ≥ {p['giris_puani']:g} (pump ≥ {p['min_puan']:g}) · Long RSI < {p['long_max_rsi']:g}, Short RSI > {p['short_min_rsi']:g} · "
            f"{p['sure_saat']:g} saat · en fazla {p['max_kaldirac']:g}x · "
            f"BTC 1 saatte %{p['btc_filtre_pct']:g} ters giderse işlem yok"
            + (f" · hedef 1'den sonra iz süren stop ({p['iz_atr']:g} ATR)" if p.get("iz_atr") else "")
            + (f" · SABİT: stop %{p['sabit_stop_pct']:g}, hedef %{p['sabit_hedef_pct']:g} (yukarıdaki stop/hedef yerine)"
               if fixed(p) else ""))


def fixed(p: dict) -> bool:
    return bool(p.get("sabit_stop_pct")) and bool(p.get("sabit_hedef_pct"))


# ---------------- Kredisiz öğrenme: stop sonrası ne oldu? ----------------

def review_stops(kb: KnowledgeBase, window_hours: float = 6.0) -> int:
    """Stop olan kural işlemlerinde, stop'tan sonraki birkaç saatte fiyat hedef 1'e gitti mi? (ücretsiz)"""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=window_hours)).isoformat(timespec="seconds")
    rows = [dict(r) for r in kb.db.execute(
        "SELECT * FROM sinyaller WHERE mod='kural' AND durum='kapandi' AND sonuc='stop' "
        "AND stop_sonrasi IS NULL AND cikis_zamani <= ?", (cutoff,))]
    done = 0
    for s in rows:
        try:
            since = int(datetime.fromisoformat(s["cikis_zamani"]).timestamp() * 1000)
            df = market_data.ohlcv(s["sembol"], "5m", limit=int(window_hours * 12), since_ms=since)
        except Exception:
            continue
        if not len(df):
            continue
        if s.get("yon") == "short":
            went = float(df["low"].min()) <= s["hedef1"]
        else:
            went = float(df["high"].max()) >= s["hedef1"]
        kb.update_signal(s["id"], stop_sonrasi="hedefe_gitti" if went else "dogru_stop")
        done += 1
    return done


def self_tune(kb: KnowledgeBase) -> str | None:
    """Stop incelemelerine göre stop mesafesini kendiliğinden ayarla (ücretsiz). Değişiklik açıklaması döner."""
    rows = kb.db.execute(
        "SELECT stop_sonrasi FROM sinyaller WHERE mod='kural' AND stop_sonrasi IN ('hedefe_gitti','dogru_stop') "
        "ORDER BY id DESC LIMIT 20").fetchall()
    if len(rows) < MIN_REVIEWED:
        return None
    early = sum(r[0] == "hedefe_gitti" for r in rows) / len(rows)
    p = load(kb)
    if early > ERKEN_STOP_ORANI_GENISLET:
        p["stop_atr"] += 0.25
        p["min_stop_pct"] += 0.1
        why = (f"son {len(rows)} stop'un %{early*100:.0f}'inde fiyat stop'tan sonra hedefe gitti: "
               "stop'larım fazla dar, genişletiyorum")
    elif early < ERKEN_STOP_ORANI_DARALT:
        p["stop_atr"] -= 0.25
        why = (f"son {len(rows)} stop'un yalnız %{early*100:.0f}'inde fiyat sonradan hedefe gitti: "
               "stop'larım doğru yerde ama gereğinden geniş olabilir, biraz daraltıyorum")
    else:
        return None
    before = load(kb)
    new = save(kb, p, why, "tecrübe")
    diff = describe_changes(before, new)
    # Aynı incelemelerle tekrar tekrar ayar yapmamak için bu incelemeleri "kullanıldı" işaretle
    kb.db.execute("UPDATE sinyaller SET stop_sonrasi = stop_sonrasi || '_k' WHERE mod='kural' "
                  "AND stop_sonrasi IN ('hedefe_gitti','dogru_stop')")
    kb.db.commit()
    return f"{why}. {diff}" if diff else None
