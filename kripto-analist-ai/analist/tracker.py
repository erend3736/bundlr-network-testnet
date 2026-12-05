"""Sinyal takipçisi: açık sinyallerin Binance fiyatını birkaç saniyede bir kontrol eder ve olay üretir.

Yaşam döngüsü (yalnız spot alım / long):
    bekliyor --fiyat alım bölgesine girdi--> aktif            "🟢 AL"
    aktif    --hedef1-->  stop girişe çekilir                  "💰 HEDEF 1: kârın yarısını al"
    aktif    --hedef2-->  kapandi (hedef2)                     "🎯 SAT: hedef 2"
    aktif    --stop-->    kapandi (stop / tp1_basabas)         "🔴 SAT: stop"
    aktif    --süre doldu--> kapandi (sure_doldu)              "⌛ süre doldu, piyasadan kapat"
    bekliyor --süre doldu--> iptal (girilmedi)                 "⚪ iptal"

R katsayısı: TP1'de pozisyonun yarısı, kalan yarı çıkışta kapatılmış varsayılır.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import config, market_data
from .knowledge import KnowledgeBase, now_iso


def fmt(x: float) -> str:
    return f"{x:,.8f}".rstrip("0").rstrip(".") if x < 1 else f"{x:,.4f}".rstrip("0").rstrip(".")


def r_multiple(s: dict, exit_price: float) -> float:
    entry, risk = s["giris_fiyati"], s["giris_fiyati"] - s["stop"]
    if risk <= 0:
        return 0.0
    if s["tp1_vuruldu"]:
        return round(0.5 * (s["hedef1"] - entry) / risk + 0.5 * (exit_price - entry) / risk, 2)
    return round((exit_price - entry) / risk, 2)


def step(s: dict, high: float, low: float, last: float, now: datetime) -> list[tuple[str, dict]]:
    """Tek sinyal için bir fiyat adımı işler. (olay_turu, güncellenecek alanlar) listesi döndürür.

    high/low: son kontrolden beri görülen en yüksek/en düşük fiyat (fitilleri kaçırmamak için).
    Aynı adımda hem stop hem hedef görülürse temkinli davranılır: stop sayılır.
    """
    events: list[tuple[str, dict]] = []
    expired = now >= datetime.fromisoformat(s["bitis"])

    if s["durum"] == "bekliyor":
        if low <= s["giris_ust"] and high >= s["giris_alt"]:
            fill = min(max(last, s["giris_alt"]), s["giris_ust"])
            upd = {"durum": "aktif", "giris_fiyati": fill, "giris_zamani": now_iso()}
            events.append(("al", upd))
            s = s | upd
            # Aynı adımda girişten sonra ne olduğunu bilemeyiz: temkinli olarak yalnız stop'u kontrol et,
            # hedefleri bir sonraki adıma bırak.
            if low <= s["stop"]:
                events.append(("stop", {"durum": "kapandi", "sonuc": "stop", "cikis_fiyati": s["stop"],
                                        "cikis_zamani": now_iso(), "r_katsayi": r_multiple(s, s["stop"])}))
            return events
        elif expired:
            return [("iptal", {"durum": "iptal", "sonuc": "girilmedi", "cikis_zamani": now_iso()})]
        else:
            return events

    if s["durum"] == "aktif":
        if low <= s["stop_guncel"]:
            exit_p = s["stop_guncel"]
            sonuc = "tp1_basabas" if s["tp1_vuruldu"] else "stop"
            events.append(("stop", {"durum": "kapandi", "sonuc": sonuc, "cikis_fiyati": exit_p,
                                    "cikis_zamani": now_iso(), "r_katsayi": r_multiple(s, exit_p)}))
            return events
        if not s["tp1_vuruldu"] and high >= s["hedef1"]:
            upd = {"tp1_vuruldu": 1, "stop_guncel": s["giris_fiyati"]}
            events.append(("tp1", upd))
            s = s | upd
        if s["tp1_vuruldu"] and high >= s["hedef2"]:
            events.append(("tp2", {"durum": "kapandi", "sonuc": "hedef2", "cikis_fiyati": s["hedef2"],
                                   "cikis_zamani": now_iso(), "r_katsayi": r_multiple(s, s["hedef2"])}))
            return events
        if expired:
            events.append(("sure", {"durum": "kapandi", "sonuc": "sure_doldu", "cikis_fiyati": last,
                                    "cikis_zamani": now_iso(), "r_katsayi": r_multiple(s, last)}))
    return events


def message(kind: str, s: dict, upd: dict) -> str:
    sym, sid = s["sembol"], s["id"]
    if kind == "al":
        return (f"🟢 AL — #{sid} {sym}\nFiyat alım bölgesinde: {fmt(upd['giris_fiyati'])}\n"
                f"Stop: {fmt(s['stop'])} · Hedef 1: {fmt(s['hedef1'])} · Hedef 2: {fmt(s['hedef2'])}")
    if kind == "tp1":
        return (f"💰 HEDEF 1 — #{sid} {sym} {fmt(s['hedef1'])}\n"
                f"Önerilen: pozisyonun yarısını SAT, stop'u girişe ({fmt(upd['stop_guncel'])}) çek. "
                f"Kalan yarı için hedef 2: {fmt(s['hedef2'])}")
    if kind == "tp2":
        return f"🎯 SAT — #{sid} {sym} hedef 2'ye ulaştı: {fmt(s['hedef2'])}  (sonuç: {upd['r_katsayi']:+}R)"
    if kind == "stop":
        if upd["sonuc"] == "tp1_basabas":
            return f"🟡 SAT — #{sid} {sym} girişe geri döndü ({fmt(upd['cikis_fiyati'])}), kalan pozisyon başa baş kapandı. Sonuç: {upd['r_katsayi']:+}R"
        return f"🔴 ZARARI KES / SAT — #{sid} {sym} stop seviyesi {fmt(upd['cikis_fiyati'])}. Sonuç: {upd['r_katsayi']:+}R"
    if kind == "sure":
        return f"⌛ #{sid} {sym} süresi doldu, piyasadan kapatılması önerilir: {fmt(upd['cikis_fiyati'])} (sonuç: {upd['r_katsayi']:+}R)"
    if kind == "iptal":
        return f"⚪ #{sid} {sym} fiyat alım bölgesine gelmedi, sinyal iptal."
    return f"#{sid} {sym}: {kind}"


_last_check: dict[int, datetime] = {}


def check(kb: KnowledgeBase) -> list[str]:
    """Tüm açık sinyalleri bir kez kontrol eder, Telegram'a gidecek mesajları döndürür."""
    sigs = kb.open_signals()
    if not sigs:
        return []
    ex = market_data._exchange(market_data.config.EXCHANGE)
    tickers = ex.fetch_tickers(sorted({s["sembol"] for s in sigs}))
    now = datetime.now(timezone.utc)
    out = []
    for s in sigs:
        last = (tickers.get(s["sembol"]) or {}).get("last")
        if last is None:
            continue
        high = low = float(last)
        # Kontroller arasında boşluk olduysa (bot yeniden başladı, ağ kesildi) aradaki 1 dakikalık mumların
        # uçlarını da hesaba kat; böylece kaçırılan iğneler (fitiller) de yakalanır.
        since = _last_check.get(s["id"])
        if since and (now - since).total_seconds() > 3 * config.TRACK_SECONDS:
            try:
                df = market_data.ohlcv(s["sembol"], "1m", limit=10, since_ms=int(since.timestamp() * 1000))
                if len(df):
                    high, low = max(high, float(df["high"].max())), min(low, float(df["low"].min()))
            except Exception:
                pass
        _last_check[s["id"]] = now
        for kind, upd in step(s, high, low, float(last), now):
            kb.update_signal(s["id"], **upd)
            out.append(message(kind, s, upd))
            s = s | upd
    return out
