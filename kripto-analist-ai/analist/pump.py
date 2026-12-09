"""Pump/dump avcısı: bütün USDT paritelerinin fiyatını dakikada bir (tek istekle) alır,
birkaç dakikada sert hareket eden coinleri yakalar. LLM kullanmaz, ücretsizdir."""
from __future__ import annotations

import os
import time
from collections import deque

from . import market_data, scanner

PUMP_1M = float(os.getenv("ANALIST_PUMP_1DK", "2.5"))   # 1 dakikada en az % hareket (erken yakalama)
PUMP_5M = float(os.getenv("ANALIST_PUMP_5DK", "4"))     # 5 dakikada en az % hareket
PUMP_15M = float(os.getenv("ANALIST_PUMP_15DK", "7"))   # 15 dakikada en az % hareket
MIN_VOLUME = float(os.getenv("ANALIST_PUMP_MIN_HACIM", "3000000"))  # 24s USDT hacmi
ALERT_COOLDOWN = 2 * 3600  # aynı coin için en fazla 2 saatte bir uyarı

_history: dict[str, deque] = {}
_alerted: dict[str, float] = {}
last_prices: dict[str, float] = {}  # son poll()'daki bütün fiyatlar (izleme listesi için)


def _change(hist: deque, now: float, seconds: int) -> float | None:
    """hist içinde 'seconds' önceki (ya da en yakın daha eski) fiyata göre % değişim."""
    past = None
    for t, p in hist:
        if now - t >= seconds:
            past = p
        else:
            break
    if past is None:
        return None
    return (hist[-1][1] / past - 1) * 100


def detect(prices: dict[str, tuple[float, float]], now: float | None = None) -> list[dict]:
    """prices: sembol -> (son fiyat, 24s USDT hacmi). Sert hareket edenleri döndürür."""
    now = now or time.time()
    out = []
    for sym, (last, qv) in prices.items():
        h = _history.setdefault(sym, deque())
        h.append((now, last))
        while h and now - h[0][0] > 20 * 60:
            h.popleft()
        if qv < MIN_VOLUME or now - _alerted.get(sym, 0) < ALERT_COOLDOWN:
            continue
        c1, c5, c15 = _change(h, now, 60), _change(h, now, 5 * 60), _change(h, now, 15 * 60)
        hit = ((c1 is not None and abs(c1) >= PUMP_1M) or (c5 is not None and abs(c5) >= PUMP_5M)
               or (c15 is not None and abs(c15) >= PUMP_15M))
        if hit:
            _alerted[sym] = now
            main = max((c for c in (c15, c5, c1) if c is not None), key=abs)
            out.append({"sembol": sym, "degisim_1dk": None if c1 is None else round(c1, 2),
                        "degisim_5dk": None if c5 is None else round(c5, 2),
                        "degisim_15dk": None if c15 is None else round(c15, 2),
                        "tur": "pump" if main > 0 else "dump", "fiyat": last, "hacim_24s": qv})
    out.sort(key=lambda r: -max(abs(r["degisim_1dk"] or 0), abs(r["degisim_5dk"] or 0), abs(r["degisim_15dk"] or 0)))
    return out


def poll() -> list[dict]:
    """Borsadan tek istekle bütün fiyatları alıp detect() çalıştırır."""
    ex = market_data._exchange(market_data.config.EXCHANGE)
    prices = {}
    for sym, t in ex.fetch_tickers().items():
        m = ex.markets.get(sym)
        if not m or not m.get("spot") or m.get("quote") != "USDT":
            continue
        base = m.get("base", "")
        if base in scanner.STABLE or base in scanner.EXCLUDE or base.endswith(scanner.LEVERAGED):
            continue
        if t.get("last"):
            prices[sym] = (float(t["last"]), float(t.get("quoteVolume") or 0))
    last_prices.clear()
    last_prices.update({s: v[0] for s, v in prices.items()})
    return detect(prices)


def move_of(hit: dict) -> float | None:
    """Hareketin büyüklüğü: en uzun ölçülmüş süredeki değişim (15 dk > 5 dk > 1 dk)."""
    for k in ("degisim_15dk", "degisim_5dk", "degisim_1dk"):
        if hit.get(k) is not None:
            return hit[k]
    return None


# Fonlama (funding) oranı: vadelide long'lar short'lara (pozitifse) ya da tersi her 8 saatte öder.
# Çok yüksekse herkes aynı taraftadır: o yönde girmek kalabalığa katılmaktır, ters dönüşte toplu
# likidasyon olur. Eşik geçmiş veride de sınanır (backtest.funding_test).
FUNDING_MAX = float(os.getenv("ANALIST_FONLAMA_MAX", "0.05"))  # % / 8 saat (normal: %0.01)


def crowded(yon: str, fr: float | None, limit: float = FUNDING_MAX) -> bool:
    return fr is not None and ((yon == "long" and fr >= limit) or (yon == "short" and fr <= -limit))


def funding_note(yon: str, fr: float | None, limit: float = FUNDING_MAX) -> tuple[str | None, str]:
    """(engel nedeni ya da None, kısa yorum)."""
    if fr is None:
        return None, ""
    if crowded(yon, fr, limit):
        side = "long" if yon == "long" else "short"
        return (f"fonlama %{fr:+.3f}: {side} tarafı aşırı kalabalık, ters dönüşte toplu likidasyon riski",
                f"fonlama %{fr:+.3f} (kalabalık)")
    if (yon == "short" and fr >= limit / 2) or (yon == "long" and fr <= -limit / 2):
        return None, f"fonlama %{fr:+.3f}: karşı taraf kalabalık, likidasyonlar hareketi hızlandırabilir"
    return None, f"fonlama %{fr:+.3f} (dengeli)"


MIN_SAMPLES = 10  # bir kurulum hakkında karar vermek için gereken en az işlem (canlı + geçmiş veri denemesi)


def setup_key(hit: dict, cand: dict) -> str:
    """Benzer durumları gruplayan anahtar: tür, yön, kural puanı ve RSI aralığı."""
    rsi = cand["ana"].get("rsi14")
    rsi_b = "?" if rsi is None else ("asiri" if rsi >= 80 or rsi <= 20 else "yuksek" if rsi >= 65 or rsi <= 35 else "normal")
    puan_b = "guclu" if cand["puan"] >= 7 else "orta"
    return f"kural|{hit['tur']}|{cand['yon']}|puan_{puan_b}|rsi_{rsi_b}"


def judge(stats: dict | None) -> tuple[bool, float, str]:
    """Geçmiş sonuçlara göre: (plan verilsin mi, güven, açıklama).

    Olasılıkla karar verir (stats.verdict): yalnız yeterli örnek varsa VE ortalamanın güven aralığının
    tamamı sıfırın altındaysa "bu kurulum zarar ettiriyor" der. 1-2 kötü sonuç tek başına bir şey değiştirmez.
    """
    from . import stats as st

    if not stats:
        return True, 0.5, "bu kurulum için henüz veri yok, öğreniyorum"
    live, bt = list(stats.get("rs") or []), list(stats.get("gecmis_rs") or [])
    v, s = st.verdict(live + bt, MIN_SAMPLES)
    src = f"{len(live)} canlı + {len(bt)} geçmiş veri denemesi"
    if v == "az_veri":
        return True, 0.5, f"bu kurulum için {s['n']}/{MIN_SAMPLES} deneme ({src}), henüz yargıya varmıyorum"
    if v == "kotu":
        return False, 0.0, (f"bu kurulum {src}nde ortalama {s['ort']:+.2f}R; büyük ihtimalle "
                            f"{s['alt']:+.2f}R ile {s['ust']:+.2f}R arası, yani gerçekten zarar ettiriyor, artık vermiyorum")
    conf = round(min(0.7, 0.45 + s["kazanma"] * 0.3 + max(min(s["temkinli"], 1), 0) * 0.1), 2)
    tag = "kanıtlanmış artı" if v == "iyi" else "belirsiz (şans payı yüksek)"
    return True, conf, f"bu kurulum: {st.describe(s)} → {tag}"


def plan_from(hit: dict, cand: dict, has_futures: bool, stats: dict | None = None,
              params: dict | None = None, why: list | None = None, tf: str = "5m",
              min_puan: float | None = None) -> dict | None:
    """Claude'suz, kural tabanlı plan: zirveyi kovalamak yerine geri çekilmede/tepkide giriş.

    params: botun öğrendiği ayarlar (rule_params); stop yöntemi, mesafeler, hedefler, filtreler.
    hit: detect() çıktısı ya da {"tur": "anlik"}; cand: scanner.scan('kisa') adayı.
    Dönen sözlük doğrudan KnowledgeBase.add_signal'e verilebilir (bitis hariç).
    why: verilirse plan çıkmadığında nedeni (Türkçe, kısa) buraya eklenir.
    """
    why = why if why is not None else []
    from .agent import safe_leverage  # döngüsel içe aktarmayı önlemek için burada
    from .rule_params import DEFAULTS, describe

    p = params or DEFAULTS
    if hit.get("tur") == "dip":  # dipten dönüş hızlı olur: girişi fiyata yakın tut (küçük bir geri çekilme yeter)
        p = p | {"giris_yakin_atr": 0.0, "giris_uzak_atr": 0.6}
    yon = {"pump": "long", "dump": "short"}.get(hit["tur"], cand["yon"])
    need = p["min_puan"] if min_puan is None else min_puan
    if cand["yon"] != yon or cand["puan"] < need:
        why.append(f"{'LONG' if cand['yon'] == 'long' else 'SHORT'} puanı {cand['puan']:g}, "
                   f"en az {need:g} istiyorum (grafikler yeterince aynı yönü göstermiyor)")
        return None  # hareket var ama trend/momentum teyidi yok: plan verme
    if yon == "short" and not has_futures:
        why.append("vadeli (futures) piyasası yok, short açılamaz")
        return None
    a = cand["ana"]
    rsi = a.get("rsi14")
    if rsi is not None and ((yon == "long" and rsi > p["long_max_rsi"]) or (yon == "short" and rsi < p["short_min_rsi"])):
        why.append(f"RSI {rsi:.0f}: " + ("aşırı ısınmış, tepeden alınmaz" if yon == "long"
                                          else "aşırı düşmüş, dipten short açılmaz"))
        return None  # öğrenilmiş filtre: aşırı ısınmış/soğumuşta işlem yok
    ok, conf, lesson = judge(stats)
    if not ok:
        why.append(lesson)
        return None
    block, fnote = funding_note(yon, hit.get("fonlama"), hit.get("fonlama_max", FUNDING_MAX))
    if block:
        why.append(block)
        return None
    price, atr = float(a["fiyat"]), float(a["atr14"])
    if atr <= 0:
        why.append("veri yetersiz")
        return None
    sign = 1 if yon == "long" else -1
    z1, z2 = price - sign * p["giris_yakin_atr"] * atr, price - sign * p["giris_uzak_atr"] * atr
    lo, hi = min(z1, z2), max(z1, z2)
    mid = (lo + hi) / 2
    stop, how = None, "ATR"
    if p["stop_yontemi"] == "yapi":  # en yakın destek (long) / direnç (short) seviyesinin ötesi
        lv = a.get("seviyeler") or {}
        if yon == "long":
            below = [x for x in lv.get("destekler", []) if x < lo]
            stop = (max(below) - 0.5 * atr) if below else None
        else:
            above = [x for x in lv.get("direncler", []) if x > hi]
            stop = (min(above) + 0.5 * atr) if above else None
        how = "yapı" if stop else "ATR (yakın seviye yok)"
    if stop is None:
        stop = mid - sign * p["stop_atr"] * atr
    risk = max(abs(mid - stop), mid * p["min_stop_pct"] / 100)  # gürültüye takılmasın
    if risk / mid * 100 > p["max_stop_pct"]:
        why.append(f"güvenli stop %{risk / mid * 100:.1f} uzakta olmalı, çok geniş "
                   f"(en fazla %{p['max_stop_pct']:g}); ödül/risk kötü")
        return None  # gereken stop çok geniş: ödül/risk kötü, plan yok
    stop = mid - sign * risk
    trail = float(p.get("iz_atr") or 0) * atr
    # İz süren stop varsa hedef 2 yalnız üst sınırdır (12R): kalan yarı büyük harekete kadar taşınabilir
    h1, h2 = mid + sign * p["hedef1_r"] * risk, mid + sign * (12 if trail else p["hedef2_r"]) * risk
    if p.get("sabit_stop_pct") and p.get("sabit_hedef_pct"):
        # Sabit deneme: stop girişten tam %x, hedef tam %y; tamamı hedefte kapanır (hedef 1 = hedef 2)
        risk = mid * p["sabit_stop_pct"] / 100
        stop, trail, how = mid - sign * risk, 0.0, f"sabit %{p['sabit_stop_pct']:g}"
        h1 = h2 = mid + sign * mid * p["sabit_hedef_pct"] / 100
    if min(lo, stop, h1, h2) <= 0:
        return None
    stop_pct = risk / mid * 100
    lev = min(p["max_kaldirac"], safe_leverage(stop_pct)) if has_futures else 1.0
    move = move_of(hit)
    what = f"{hit['tur']} %{move:+.1f}" if move is not None else f"{hit['tur']} {yon}"
    return {
        "sembol": hit["sembol"], "yon": yon, "kaldirac": lev, "mod": "kural", "zaman_dilimi": tf,
        "olusturma_fiyati": price, "giris_alt": lo, "giris_ust": hi, "stop": stop, "hedef1": h1, "hedef2": h2,
        "guven": conf, "kurulum": setup_key(hit, cand), "_sure_saat": p["sure_saat"], "iz_mesafe": trail or None,
        "fonlama": hit.get("fonlama"),
        "gerekce": (f"KURAL TABANLI (Claude incelemedi): {what}, kural puanı {cand['puan']} "
                    f"({', '.join(cand['nedenler'][:3])}). Zirve kovalanmaz; "
                    f"{'geri çekilmede' if yon == 'long' else 'tepkide'} giriş, stop {how} ile."
                    + (f" {fnote[0].upper()}{fnote[1:]}." if fnote else "") + f" Tecrübe: {lesson}."),
    }
