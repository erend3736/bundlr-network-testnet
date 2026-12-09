"""Sinyal takipçisi: açık sinyallerin Binance fiyatını birkaç saniyede bir kontrol eder ve olay üretir.

Hem LONG (alım) hem SHORT (açığa satış) desteklenir. SHORT sinyaller fiyatlar ters çevrilerek
(p -> -p) aynı LONG mantığıyla işlenir; böylece iki yön için tek ve test edilmiş bir kural seti olur.

Yaşam döngüsü:
    bekliyor --fiyat giriş bölgesine girdi--> aktif           "🟢 LONG GİR / 🔴 SHORT GİR — girdin mi?"
    aktif    --hedef1-->  stop girişe çekilir                  "💰 yarısını kapat"
    aktif    --hedef2-->  kapandi (hedef2)                     "🎯 şimdi kapat"
    aktif    --stop-->    kapandi (stop / tp1_basabas)         "🛑 şimdi stop ol"
    aktif    --süre doldu--> kapandi (sure_doldu)              "⌛ şimdi kapat"
    bekliyor --süre doldu--> iptal (girilmedi)

Kullanıcı "girmedim" dediyse ara mesajlar gönderilmez, yalnız sonuç (öğrenme için) kısa not olarak gelir.
R katsayısı: hedef 1'de pozisyonun yarısı, kalan yarı çıkışta kapatılmış varsayılır.
"""
from __future__ import annotations

from datetime import datetime, timezone

from . import config, market_data
from .knowledge import KnowledgeBase, now_iso

MIRRORED_PRICE_KEYS = ("giris_fiyati", "cikis_fiyati", "stop_guncel", "stop", "hedef1", "hedef2", "kullanici_giris")


def fmt(x: float) -> str:
    x = float(x)
    return f"{x:,.8f}".rstrip("0").rstrip(".") if abs(x) < 1 else f"{x:,.4f}".rstrip("0").rstrip(".")


def _mirror(s: dict) -> dict:
    """SHORT sinyali LONG'a çevir (fiyatları negatif yap, bölge sınırlarını yer değiştir)."""
    m = dict(s)
    for k in MIRRORED_PRICE_KEYS:
        if m.get(k) is not None:
            m[k] = -m[k]
    m["giris_alt"], m["giris_ust"] = -s["giris_ust"], -s["giris_alt"]
    return m


def r_multiple(s: dict, exit_price: float) -> float:
    """LONG koordinatlarında R hesabı (SHORT için çağırmadan önce _mirror uygulanmış olmalı)."""
    entry, risk = s["giris_fiyati"], s["giris_fiyati"] - s["stop"]
    if risk <= 0:
        return 0.0
    if s["tp1_vuruldu"]:
        return round(0.5 * (s["hedef1"] - entry) / risk + 0.5 * (exit_price - entry) / risk, 2)
    return round((exit_price - entry) / risk, 2)


def _close(kind: str, sonuc: str, s: dict, exit_p: float) -> tuple[str, dict]:
    return kind, {"durum": "kapandi", "sonuc": sonuc, "cikis_fiyati": exit_p,
                  "cikis_zamani": now_iso(), "r_katsayi": r_multiple(s, exit_p)}


def _step_long(s: dict, high: float, low: float, last: float, now: datetime) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    expired = now >= datetime.fromisoformat(s["bitis"])

    if s["durum"] == "bekliyor":
        if low <= s["giris_ust"] and high >= s["giris_alt"]:
            fill = min(max(last, s["giris_alt"]), s["giris_ust"])
            upd = {"durum": "aktif", "giris_fiyati": fill, "giris_zamani": now_iso()}
            events.append(("al", upd))
            s = s | upd
            # Aynı adımda girişten sonra ne olduğunu bilemeyiz: temkinli olarak yalnız stop'u kontrol et.
            if low <= s["stop"]:
                events.append(_close("stop", "stop", s, s["stop"]))
            return events
        if expired:
            return [("iptal", {"durum": "iptal", "sonuc": "girilmedi", "cikis_zamani": now_iso()})]
        return events

    if s["durum"] == "aktif":
        if low <= s["stop_guncel"]:
            events.append(_close("stop", "tp1_basabas" if s["tp1_vuruldu"] else "stop", s, s["stop_guncel"]))
            return events
        if not s["tp1_vuruldu"] and high >= s["hedef1"]:
            upd = {"tp1_vuruldu": 1, "stop_guncel": s["giris_fiyati"]}
            events.append(("tp1", upd))
            s = s | upd
        trail = s.get("iz_mesafe")
        # iz süren stop: fiyat lehimize gittikçe stop da arkasından gelir (trend takibinde girişten itibaren)
        if (s["tp1_vuruldu"] or s.get("iz_bastan")) and trail:
            new_stop = high - trail
            if new_stop > s["stop_guncel"]:
                upd = {"stop_guncel": new_stop}
                events.append(("iz", upd))
                s = s | upd
        if s["tp1_vuruldu"] and high >= s["hedef2"]:
            events.append(_close("tp2", "hedef2", s, s["hedef2"]))
            return events
        if expired:
            events.append(_close("sure", "sure_doldu", s, last))
    return events


def step(s: dict, high: float, low: float, last: float, now: datetime) -> list[tuple[str, dict]]:
    """Tek sinyal için bir fiyat adımı. (olay_türü, güncellenecek alanlar) listesi döndürür.

    high/low: son kontrolden beri görülen en yüksek/en düşük fiyat. Aynı adımda hem stop hem hedef
    görülürse temkinli davranılır: stop sayılır.
    """
    if s.get("yon", "long") != "short":
        return _step_long(s, high, low, last, now)
    events = _step_long(_mirror(s), -low, -high, -last, now)
    out = []
    for kind, upd in events:
        upd = {k: (-v if k in MIRRORED_PRICE_KEYS and v is not None else v) for k, v in upd.items()}
        out.append((kind, upd))
    return out


def manual_close(s: dict, price: float) -> dict:
    """Kullanıcı 'çıktım' dediğinde sinyali o anki fiyattan kapat."""
    m = _mirror(s) if s.get("yon") == "short" else s
    p = -price if s.get("yon") == "short" else price
    if m["durum"] != "aktif" or m.get("giris_fiyati") is None:
        return {"durum": "iptal", "sonuc": "kullanici_iptal", "cikis_zamani": now_iso()}
    return {"durum": "kapandi", "sonuc": "kullanici_kapatti", "cikis_fiyati": price,
            "kullanici_cikis": price, "cikis_zamani": now_iso(), "r_katsayi": r_multiple(m, p)}


def user_entry(s: dict) -> float | None:
    """Kullanıcının giriş fiyatı; botun girişinden %30'dan fazla sapıyorsa (yazım hatası) botunkini kullan."""
    bot, user = s.get("giris_fiyati"), s.get("kullanici_giris")
    if user and bot and abs(user / bot - 1) > 0.3:
        return bot
    return user or bot


def _pnl_pct(s: dict, exit_price: float) -> str:
    entry = user_entry(s)
    if not entry:
        return ""
    pct = (exit_price / entry - 1) * 100 * (-1 if s.get("yon") == "short" else 1)
    return f" ({pct:+.2f}% senin girişine göre)" if s.get("kullanici") == "girdi" else f" ({pct:+.2f}%)"


def message(kind: str, s: dict, upd: dict) -> tuple[str, list[tuple[str, str]] | None] | None:
    """Olay için (metin, butonlar) döndürür; gönderilmeyecekse None."""
    sym, sid, yon = s["sembol"], s["id"], s.get("yon", "long")
    user = s.get("kullanici")
    is_short = yon == "short"
    side = "SHORT" if is_short else "LONG"
    close_word = "KAPAT (geri al)" if is_short else "SAT"

    if kind == "iz":  # iz süren stop: yalnız kilitlenen kâr her +1R arttığında (girdiyse) haber ver
        if user != "girdi":
            return None
        sign = -1 if is_short else 1
        entry, risk = s["giris_fiyati"], abs(s["giris_fiyati"] - s["stop"])
        if not risk:
            return None
        old = int(sign * (s["stop_guncel"] - entry) / risk)
        new = int(sign * (upd["stop_guncel"] - entry) / risk)
        if new <= max(old, 0):
            return None
        return (f"🔒 #{sid} {sym}: stop'u {fmt(upd['stop_guncel'])} seviyesine çek. "
                f"En kötü ihtimalle bile kalan yarıda +{new}R kâr kilitlendi; fiyat gittikçe takip ediyorum."), None

    if user == "girmedi":  # ara mesaj yok; yalnız sonuç notu
        if kind in ("tp2", "stop", "sure"):
            return f"ℹ️ #{sid} {sym} ({side}, girmediğin sinyal) sonucu: {upd['r_katsayi']:+}R", None
        return None

    if kind == "al":
        if user == "girdi":
            return f"📍 #{sid} {sym}: fiyat giriş bölgesine geldi ({fmt(upd['giris_fiyati'])}). Pozisyonun takipte.", None
        lev = float(s.get("kaldirac") or 1)
        lx = f"{lev:g}x " if lev > 1 else ""
        head = f"🔴 {lx}SHORT GİR" if is_short else (f"🟢 {lx}LONG GİR" if lev > 1 else "🟢 LONG GİR (AL)")
        return (
            f"{head} — #{sid} {sym}\n"
            f"Fiyat giriş bölgesinde: {fmt(upd['giris_fiyati'])}\n"
            f"🛑 Stop: {fmt(s['stop'])} · 🎯 Hedef 1: {fmt(s['hedef1'])} · Hedef 2: {fmt(s['hedef2'])}\n"
            + ("Vadeli (futures) işlem. 5x'in üstüne çıkma ve stop'u borsaya MUTLAKA gir.\n" if is_short or lev > 1 else "Stop emrini borsaya da girmeni öneririm.\n")
            + "\nİşleme girdin mi?",
            [("✅ Girdim", f"g:{sid}"), ("❌ Girmedim", f"n:{sid}")],
        )
    if kind == "tp1":
        rest = (f"Kalan yarıyı iz süren stop'la taşıyorum: fiyat gittikçe stop'u arkasından getireceğim "
                f"(büyük hareket yakalanabilsin, en fazla {fmt(s['hedef2'])})" if s.get("iz_mesafe")
                else f"Kalan yarı için hedef 2: {fmt(s['hedef2'])}")
        txt = (f"💰 HEDEF 1 — #{sid} {sym} {fmt(s['hedef1'])}\n"
               f"{'👉 ŞİMDİ' if user == 'girdi' else 'Önerilen:'} pozisyonun YARISINI {close_word}, "
               f"stop'u girişe ({fmt(upd['stop_guncel'])}) çek. {rest}"
               + _pnl_pct(s, s["hedef1"]))
        return txt, ([("✅ Yarısını kapattım", f"h:{sid}"), ("🚪 Tamamen çıktım", f"c:{sid}")]
                     if user == "girdi" else None)
    if kind == "tp2":
        return (f"🎯 ŞİMDİ {close_word} — #{sid} {sym} hedef 2'ye ulaştı: {fmt(s['hedef2'])}"
                f"{_pnl_pct(s, s['hedef2'])} · sonuç {upd['r_katsayi']:+}R"), None
    if kind == "stop":
        if upd["sonuc"] == "tp1_basabas":
            if upd["r_katsayi"] > 0.9 and s.get("iz_mesafe"):
                return (f"🎯 ŞİMDİ {close_word} — #{sid} {sym} iz süren stop'a geldi ({fmt(upd['cikis_fiyati'])}). "
                        f"Kalan yarıyı kapat{_pnl_pct(s, upd['cikis_fiyati'])}. Sonuç: {upd['r_katsayi']:+}R"), None
            return (f"🟡 ŞİMDİ {close_word} — #{sid} {sym} girişe geri döndü ({fmt(upd['cikis_fiyati'])}). "
                    f"Kalan yarıyı başa baş kapat. Sonuç: {upd['r_katsayi']:+}R"), None
        return (f"🛑 ŞİMDİ STOP OL — #{sid} {sym} stop seviyesi {fmt(upd['cikis_fiyati'])}. "
                f"Pozisyonu kapat, zararı küçük tut{_pnl_pct(s, upd['cikis_fiyati'])}. Sonuç: {upd['r_katsayi']:+}R"), None
    if kind == "sure":
        return (f"⌛ #{sid} {sym} süresi doldu — ŞİMDİ {close_word}: {fmt(upd['cikis_fiyati'])}"
                f"{_pnl_pct(s, upd['cikis_fiyati'])} (sonuç {upd['r_katsayi']:+}R)"), None
    if kind == "iptal":
        return f"⚪ #{sid} {sym} fiyat giriş bölgesine gelmedi, sinyal iptal.", None
    return f"#{sid} {sym}: {kind}", None


_last_check: dict[int, datetime] = {}


def check_shadows(kb: KnowledgeBase, ex=None) -> int:
    """B cüzdanının ikiz pozisyonlarını (sabit %1/%3) sessizce ilerlet. Kapananların sayısını döner."""
    sh = kb.open_shadows()
    if not sh:
        return 0
    ex = ex or market_data._exchange(market_data.config.EXCHANGE)
    tickers = ex.fetch_tickers(sorted({s["sembol"] for s in sh}))
    now, closed = datetime.now(timezone.utc), 0
    for s in sh:
        last = (tickers.get(s["sembol"]) or {}).get("last")
        if last is None:
            continue
        for _, upd in step(s, float(last), float(last), float(last), now):
            kb.update_shadow(s["id"], **upd)
            s = s | upd
        closed += s["durum"] == "kapandi"
    return closed


def backfill_shadows(kb: KnowledgeBase) -> int:
    """Açık sinyallere ikiz aç (A/B cüzdanlarına ekle). Zaten girilmiş olanlarda girişten bu yana fiyat yolunu
    mumlarla oynat: arada %1 stop ya da %3 hedef görüldüyse ikiz ona göre kapanır (temkinli: aynı mumda stop önce)."""
    made = kb.add_missing_shadows()
    for gid in made:
        g = dict(kb.db.execute("SELECT * FROM golge WHERE id=?", (gid,)).fetchone())
        if g["durum"] != "aktif" or not g.get("giris_zamani"):
            continue
        try:
            since = datetime.fromisoformat(g["giris_zamani"])
            if since.tzinfo is None:
                since = since.replace(tzinfo=timezone.utc)
            hours = (datetime.now(timezone.utc) - since).total_seconds() / 3600
            tf = "1m" if hours <= 15 else "5m" if hours <= 80 else "1h"
            df = market_data.ohlcv(g["sembol"], tf, limit=1000, since_ms=int(since.timestamp() * 1000))
        except Exception:
            continue
        for t, row in df.iterrows():
            for _, upd in step(g, float(row["high"]), float(row["low"]), float(row["close"]), t.to_pydatetime()):
                kb.update_shadow(gid, **upd)
                g = g | upd
            if g["durum"] != "aktif":
                break
    return len(made)


def check(kb: KnowledgeBase) -> list[dict]:
    """Tüm açık sinyalleri bir kez kontrol eder. Gönderilecek mesajlar: [{"text", "buttons"}]."""
    try:
        check_shadows(kb)
    except Exception:
        pass  # ikizler asıl takibi asla bozmasın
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
            msg = message(kind, s, upd)
            if msg:
                text = msg[0]
                if s.get("kullanici") == "girdi" and upd.get("durum") == "kapandi":
                    from .portfolio import virtual_line
                    text += virtual_line(kb, s["id"])
                out.append({"text": text, "buttons": msg[1], "sid": s["id"]})
            s = s | upd
    return out
