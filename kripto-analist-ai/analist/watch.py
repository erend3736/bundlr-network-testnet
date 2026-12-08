"""Teyit bekleyen fırsatlar (ücretsiz): "şimdi girme, şu olursa gir".

1. Geri çekilme: bir coin fırladığında zirve kovalanmaz. Hareketin %38-62'si kadar geri çekilme bölgesi
   belirlenir; fiyat oraya gelirse grafik yeniden incelenir ve kurallar teyit ederse plan verilir.
   (Dump'ta tersi: tepki yükselişinde short.)
2. Haber: kötü (ya da iyi) haber çıkan coin 2 saat izlenir. Haberin etkisi olasılık olarak düşünülür; işlem
   ancak grafik de aynı yönü teyit ederse (kural puanı yeterli VE fiyat o yöne dönmüş) açılır.
3. Dipten alım: kötü haberde piyasa çoğu zaman aşırı tepki verir. Fiyat haberden sonra yeterince düştüyse
   (altcoin %3, BTC %1,5) ve satış baskısının bittiği grafikte görülürse (RSI dipten dönüyor, MACD yukarı
   dönüyor, son mum yeşil) 6 saat içinde LONG planı verilir. Hangisinin (short mu dip alımı mı) gerçekten
   kazandırdığını bot kendi sonuçlarından öğrenir.
Her iki türün sonuçları ayrı kurulum anahtarlarıyla (kural|cekilme|..., kural|haber|...) kaydedilir; bot
hangisinin gerçekten işe yaradığını olasılıkla öğrenir (pump.judge).
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

from . import guard, market_data, pump, rule_params, scanner, tracker
from .knowledge import KnowledgeBase

PULLBACK_HOURS = 3
NEWS_HOURS = 2
NEWS_EVAL_SECONDS = 300
DIP_HOURS = 6
DIP_MIN_DROP = {"BTC/USDT": 1.5}   # haberden sonra en az bu kadar % düşüş (diğerleri için DIP_DEFAULT)
DIP_DEFAULT = 3.0
_last_eval: dict[int, float] = {}


def _iso(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat(timespec="seconds")


def add_pullback(kb: KnowledgeBase, hit: dict) -> dict | None:
    """Pump/dump sonrası geri çekilme takibi. Bölgeyi döndürür."""
    move = hit.get("degisim_15dk") if hit.get("degisim_15dk") is not None else hit.get("degisim_5dk")
    if not move:
        return None
    price = float(hit["fiyat"])
    base = price / (1 + move / 100)          # hareketten önceki fiyat
    span = price - base                      # pump'ta +, dump'ta -
    a, b = price - 0.382 * span, price - 0.618 * span
    yon = "long" if hit["tur"] == "pump" else "short"
    if any(w["sembol"] == hit["sembol"] and w["tur"] == "cekilme" for w in kb.open_watches()):
        return None
    w = {"sembol": hit["sembol"], "yon": yon, "tur": "cekilme", "alt": min(a, b), "ust": max(a, b),
         "neden": f"{hit['tur']} %{move:+.1f}", "bitis": _iso(PULLBACK_HOURS)}
    kb.add_watch(**w)
    return w


def add_news(kb: KnowledgeBase, symbol: str, yon: str, title: str) -> bool:
    if any(w["sembol"] == symbol and w["tur"] == "haber" for w in kb.open_watches()):
        return False
    kb.add_watch(sembol=symbol, yon=yon, tur="haber", neden=title[:200], bitis=_iso(NEWS_HOURS))
    return True


LISTING_HOURS = 2


def add_listing(kb: KnowledgeBase, symbol: str, title: str) -> bool:
    """Binance listeleme duyurusu: 2 saat izle, fiyat yükselir ve grafik teyit ederse LONG."""
    if any(w["sembol"] == symbol and w["tur"] == "listeleme" for w in kb.open_watches()):
        return False
    kb.add_watch(sembol=symbol, yon="long", tur="listeleme", neden=title[:200], bitis=_iso(LISTING_HOURS))
    return True


def add_dip(kb: KnowledgeBase, symbol: str, price: float | None, title: str) -> bool:
    """Kötü haber sonrası dipten alım takibi. ust = haber anındaki fiyat (düşüşü ölçmek için)."""
    if not price or any(w["sembol"] == symbol and w["tur"] == "dip" for w in kb.open_watches()):
        return False
    kb.add_watch(sembol=symbol, yon="long", tur="dip", ust=price, neden=title[:200], bitis=_iso(DIP_HOURS))
    return True


def dip_turned(ana: dict) -> str | None:
    """Satış baskısı bitti mi? Bittiyse None, bitmediyse nedeni."""
    r, rp = ana.get("rsi14"), ana.get("rsi14_onceki")
    m = ana.get("macd") or {}
    last = (ana.get("degisim_%") or {}).get("1")
    if r is None or rp is None or min(r, rp) > 45:
        return "RSI aşırı satıma inmedi"
    if r <= rp:
        return "RSI hâlâ düşüyor"
    if m.get("histogram") is None or m["histogram"] <= m.get("histogram_onceki", 0):
        return "MACD henüz yukarı dönmedi"
    if last is None or last <= 0:
        return "son mum hâlâ kırmızı"
    return None


def _plan(kb: KnowledgeBase, w: dict, require_move: bool) -> tuple[dict | None, str]:
    """Grafiği yeniden incele: teyit varsa sinyal kaydı, yoksa nedeni."""
    cands = scanner.scan("kisa", symbols=[w["sembol"]], top=2, min_score=-99, directions=(w["yon"],))
    if not cands:
        return None, "veri alınamadı"
    c = cands[0]
    if w["tur"] == "dip":
        not_yet = dip_turned(c["ana"])
        if not_yet:
            return None, not_yet
    elif require_move:  # haber: fiyat da haberin yönüne dönmüş olmalı (son ~35 dk)
        chg = (c["ana"].get("degisim_%") or {}).get("7")
        if chg is None or (w["yon"] == "short" and chg >= 0) or (w["yon"] == "long" and chg <= 0):
            return None, "fiyat henüz haberin yönünde hareket etmiyor"
    block = guard.check(kb, w["sembol"], w["yon"])
    if block:
        return None, block
    from .backtest import STRATEGY_NAME, strategy_ok
    if not strategy_ok(kb, w["tur"]):
        return None, f"geçmiş veride {STRATEGY_NAME.get(w['tur'], w['tur'])} zarar ettirdi"
    from .backtest import funding_ok
    hit = {"sembol": w["sembol"], "tur": w["tur"], "fiyat": c["ana"]["fiyat"],
           "fonlama": market_data.funding_pct(w["sembol"]),
           "fonlama_max": pump.FUNDING_MAX if funding_ok(kb) else 999}
    stats = kb.setup_stats(pump.setup_key(hit, c))
    why: list[str] = []
    plan = pump.plan_from(hit, c, bool(market_data.futures_symbol(w["sembol"])), stats, rule_params.load(kb), why,
                          min_puan=-99 if w["tur"] == "dip" else None)  # dipte trend puanı düşüktür, dönüş teyidi yeter
    if not plan:
        return None, why[0] if why else "kurallarıma uymadı"
    label = {"cekilme": "geri çekilme sonrası teyit",
             "dip": f"kötü haber sonrası aşırı düşüşten dönüş ({w['neden'][:80]})",
             "listeleme": f"Binance listeleme duyurusu + teknik teyit ({w['neden'][:80]})"}.get(
        w["tur"], f"haber + teknik teyit ({w['neden'][:80]})")
    plan["gerekce"] = f"{label}. " + plan["gerekce"]
    plan["bitis"] = _iso(plan.pop("_sure_saat"))
    return kb.signal(kb.add_signal(**plan)), ""


def check(kb: KnowledgeBase, prices: dict[str, float]) -> list[dict]:
    """Dakikada bir: izlenen fırsatları kontrol et. Gönderilecek olaylar: {'tur','w','sig'|'neden'}."""
    out = []
    now = datetime.now(timezone.utc)
    open_syms = {s["sembol"] for s in kb.open_signals()}
    for w in kb.open_watches():
        if now >= datetime.fromisoformat(w["bitis"]):
            kb.update_watch(w["id"], durum="bitti")
            continue
        if w["sembol"] in open_syms:
            continue  # o coinde zaten açık işlem var: bekle
        price = prices.get(w["sembol"])
        if w["tur"] == "dip":
            drop = DIP_MIN_DROP.get(w["sembol"], DIP_DEFAULT)
            if price is None or not w["ust"] or (price / w["ust"] - 1) * 100 > -drop:
                continue  # henüz yeterince düşmedi
            if time.time() - _last_eval.get(w["id"], 0) < NEWS_EVAL_SECONDS:
                continue
            _last_eval[w["id"]] = time.time()
            sig, reason = _plan(kb, w, require_move=False)
            if sig:
                kb.update_watch(w["id"], durum="tetiklendi")
                out.append({"tur": "dip", "w": w, "sig": sig, "neden": "", "fiyat": price,
                            "dusus": round((price / w["ust"] - 1) * 100, 1)})
            continue
        if w["tur"] == "cekilme":
            if price is None or not (w["alt"] <= price <= w["ust"]):
                continue
            sig, reason = _plan(kb, w, require_move=False)
            kb.update_watch(w["id"], durum="tetiklendi" if sig else "vazgecildi")
            out.append({"tur": "cekilme", "w": w, "sig": sig, "neden": reason, "fiyat": price})
        else:
            if time.time() - _last_eval.get(w["id"], 0) < NEWS_EVAL_SECONDS:
                continue
            _last_eval[w["id"]] = time.time()
            sig, reason = _plan(kb, w, require_move=True)
            if sig:
                kb.update_watch(w["id"], durum="tetiklendi")
                out.append({"tur": w["tur"], "w": w, "sig": sig, "neden": "", "fiyat": price})
    return out


def zone_text(w: dict) -> str:
    return f"{tracker.fmt(w['alt'])} – {tracker.fmt(w['ust'])}"
