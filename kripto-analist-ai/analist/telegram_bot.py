"""Telegram botu: ajanı telefondan yönetmek için.

Ortam değişkenleri:
    TELEGRAM_BOT_TOKEN          @BotFather'ın verdiği anahtar (zorunlu)
    TELEGRAM_IZINLI_KULLANICI   Botu kullanabilecek Telegram kullanıcı kimliği/kimlikleri (virgülle)
                                Boşsa bot yalnızca /start'a cevap verip kimliğinizi söyler.
    ANALIST_OTOMATIK_TARAMA     Otomatik fırsat taraması, "mod:saat" virgülle (varsayılan "orta:4").
                                Örn. "kisa:1,orta:4,uzun:24". Boş = kapalı.
    ANALIST_ANLIK_DAKIKA        Anlık fırsat taraması aralığı, dakika (varsayılan 15, 0 = kapalı).
    ANALIST_ANLIK_MODLAR        Anlık taramanın modları (varsayılan "orta"; örn. "kisa,orta").
    ANALIST_ANLIK_ESIK          Claude'a inceletmek için gereken en düşük kural puanı (varsayılan 6).
    ANALIST_MAX_ANALIZ_GUN      Anlık/haber tetikli Claude analizlerinin günlük üst sınırı (varsayılan 12).

Çalıştırma:  python -m analist.telegram_bot
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import subprocess
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from . import (agent, config, learning, library, market_data, market_overview, news, portfolio, pump, rule_params,
               scanner, tracker)
from .knowledge import KnowledgeBase

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("analist.bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ALLOWED = {int(x) for x in os.environ.get("TELEGRAM_IZINLI_KULLANICI", "").replace(" ", "").split(",") if x}
AUTO_SCANS = {
    m.split(":")[0].strip(): float(m.split(":")[1])
    for m in os.getenv("ANALIST_OTOMATIK_TARAMA", "orta:4").split(",")
    if ":" in m and m.split(":")[0].strip() in scanner.MODES
}
_scan_lock = asyncio.Lock()
_playbook_lock = asyncio.Lock()

INSTANT_MINUTES = float(os.getenv("ANALIST_ANLIK_DAKIKA", "10"))
INSTANT_MODES = [m.strip() for m in os.getenv("ANALIST_ANLIK_MODLAR", "kisa,orta").split(",") if m.strip() in scanner.MODES]
INSTANT_THRESHOLD = float(os.getenv("ANALIST_ANLIK_ESIK", "6"))
MAX_ANALYSES_DAY = int(os.getenv("ANALIST_MAX_ANALIZ_GUN", "12"))
COOLDOWN_HOURS = 6  # aynı coini en fazla 6 saatte bir Claude'a inceletir

# Tasarruf modu: Claude kredisini korur. Açıkken otomatik tam tarama ve haber yorumu kapanır,
# anlık inceleme günde en fazla SAVER_MAX_DAY olur; yalnız pozisyonundaki coinle ilgili haber incelenir.
SAVER_FILE = config.ROOT / "veri" / ".tasarruf"
SAVER_MAX_DAY = 3


def saver_on() -> bool:
    return SAVER_FILE.exists()


# Claude kredisi bitince: otomatik işler ücretsiz kurallarla devam eder, saatte bir yeniden denenir.
CREDIT_RETRY = 3600
_credit_out_since = 0.0


def claude_ok() -> bool:
    return time.time() - _credit_out_since > CREDIT_RETRY


def is_credit_error(exc: Exception) -> bool:
    t = str(exc).lower()
    return "credit balance" in t or "billing" in t or "insufficient" in t or "quota" in t


async def mark_credit_out(bot) -> None:
    global _credit_out_since
    first = claude_ok()
    _credit_out_since = time.time()
    if first:
        await broadcast(bot, "💳 Claude kredisi bitti. Ücretsiz modda devam ediyorum: fiyat takibi, pump avı, "
                             "kural tabanlı planlar ve sonuçlardan öğrenme çalışıyor. Kredi yükleyince saatte bir "
                             "kontrol edip akıllı analize kendiliğinden dönerim.")

UPDATE_URL = ("https://raw.githubusercontent.com/erend3736/bundlr-network-testnet/"
              "claude/quirky-planck-4hqcys/kripto-analist-ai/kur.sh")
UPDATE_LOG = "/var/log/kripto-guncelle.log"
UPDATE_MARKER = config.ROOT / "veri" / ".guncelleme_bekliyor"
MAX_MSG = 3800  # Telegram sınırı 4096

YARDIM = """Kripto Analist AI 🤖

/firsat — bütün piyasayı tara, al-sat fırsatı bul (orta vade: 1 sa-4 sa)
/firsat kisa — 1-6 saatlik kısa işlem fırsatı (5 dk grafik)
/firsat uzun — günlük grafiklerde fırsat
/sinyaller — takipteki sinyaller ve durumları
/sanal — sanal kasa: "Girdim" dediğin işlemlerle 100$ kaç dolar oldu (gerçek para yok)
/giris 12 56.4 — 12 numaralı işleme 56.4'ten girdim (takibe al)
/cikis 12 — 12 numaralı işlemden çıktım
/iptal 12 — 12 numaralı sinyalin takibini bırak
/analiz BTC — tek coin için tam analiz + rapor
/analiz ETH FOMC'ye odaklan — ek talimatla analiz
/haberler — son haberlerin kısa yorumu (olumlu/olumsuz, ne yapmalı)
/haberler ETF — anahtar kelimeyle filtre
/piyasa — korku/açgözlülük, BTC hakimiyeti, fonlama oranları
/kaynaklar — haber kaynaklarının çalışma durumu
/ogren — kapanan sinyallerden ders çıkar, kurallarını güncelle
/ogrendiklerim — kaç kitap okudu, kaç denemeden ders çıkardı, hangi kurulumlar kazandırıyor
/kurallar — ajanın güncel çalışma kitabı (playbook)
/istatistik — sinyal başarı oranı ve kâr/zarar (R)
/tasarruf ac — Claude kredisini koru (az inceleme) · /tasarruf kapat
/guncelle — yeni sürümü indir ve botu yeniden başlat
/surum — çalışan sürüm
/kimlik — Telegram kullanıcı kimliğiniz

📚 Bir PDF/TXT kitap gönderin: okuyup ders çıkarır.
🚀 Pump/dump avcısı: her dakika bütün coinlere bakar; 5 dakikada %{p5:g} ya da 15 dakikada %{p15:g}
   hareket eden coini hemen bildirir ve kâr fırsatı var mı inceler (en fazla 5x kaldıraç önerir).
⚡ Anlık fırsat: {anlik}. Güçlü bir LONG veya SHORT kurulumu çıkınca hemen yazar.
🔔 Sinyalleri Binance'ten {saniye} saniyede bir izler. Fiyat giriş bölgesine gelince "GİR" yazıp
   "Girdin mi?" diye sorar. ✅ Girdim derseniz pozisyonunuzu takip eder; hedefte "ŞİMDİ SAT/KAPAT",
   stop'ta "ŞİMDİ STOP OL" mesajı atar.
⏰ Otomatik tam tarama: {otomatik}
📰 {kaynak} haber kaynağını {haber_dk} dakikada bir tarar; önemli bir gelişme olursa SON DAKİKA bildirimi atar.
   Haberde bir coin geçerse o coini haber + grafikle birlikte inceler; o coinde pozisyonunuz varsa uyarır.

Yatırım tavsiyesi değildir."""


def _kb() -> KnowledgeBase:
    # SQLite bağlantısı iş parçacıkları arasında paylaşılamaz; her işte yenisi açılır.
    return KnowledgeBase()


def _keyboard(buttons) -> InlineKeyboardMarkup | None:
    if not buttons:
        return None
    return InlineKeyboardMarkup([[InlineKeyboardButton(t, callback_data=d) for t, d in buttons]])


def entry_buttons(sid: int) -> list[tuple[str, str]]:
    return [("✅ Girdim", f"g:{sid}"), ("❌ Girmedim", f"n:{sid}")]


async def broadcast(bot, text: str, buttons=None, chat_ids=None) -> None:
    for c in chat_ids or ALLOWED:
        await bot.send_message(chat_id=c, text=text[:MAX_MSG], reply_markup=_keyboard(buttons),
                               disable_web_page_preview=True)


def _since(hours: float) -> str:
    return (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="seconds")


def _symbol(text: str) -> str:
    s = text.strip().upper()
    return s if "/" in s else f"{s}/USDT"


def _authorized(update: Update) -> bool:
    return bool(update.effective_user) and update.effective_user.id in ALLOWED


async def _deny(update: Update) -> None:
    await update.message.reply_text(
        "Bu bot özel. Sahibiyseniz şu kimliği TELEGRAM_IZINLI_KULLANICI ayarına yazın: "
        f"{update.effective_user.id}"
    )


def guarded(fn):
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        if not _authorized(update):
            return await _deny(update)
        try:
            return await fn(update, context)
        except Exception as exc:
            if is_credit_error(exc):
                await mark_credit_out(context.bot)
                return await update.message.reply_text(
                    "💳 Claude kredisi bitti, bu komut kredi istiyor. Konsoldan bakiye yükleyince tekrar deneyin. "
                    "Ücretsiz komutlar çalışıyor: /sinyaller /piyasa /ogrendiklerim /istatistik")
            log.exception("komut hatası")
            await update.message.reply_text(f"⚠️ Hata: {exc}")
    return wrapper


async def send_report(bot, chat_id: int, path: str, title: str) -> None:
    text = Path(path).read_text(encoding="utf-8")
    await bot.send_message(chat_id=chat_id, text=f"📊 {title}\n\n{agent.short_summary(text)}")
    with open(path, "rb") as f:
        await bot.send_document(chat_id=chat_id, document=f, filename=Path(path).name,
                                caption="Ayrıntılı rapor (isterseniz açın)")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return await _deny(update)
    await update.message.reply_text(
        YARDIM.format(p5=pump.PUMP_5M, p15=pump.PUMP_15M, saniye=config.TRACK_SECONDS, kaynak=len(config.NEWS_FEEDS), haber_dk=config.NEWS_MINUTES, otomatik=", ".join(f"{m} her {h:g} saatte" for m, h in AUTO_SCANS.items()) or "kapalı",
                     anlik=(f"{', '.join(INSTANT_MODES)} her {INSTANT_MINUTES:g} dakikada, günde en fazla {MAX_ANALYSES_DAY} inceleme"
                            if INSTANT_MINUTES > 0 and INSTANT_MODES else "kapalı"))
    )


async def kimlik(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Kullanıcı kimliğiniz: {update.effective_user.id}")


@guarded
async def analiz(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args:
        return await update.message.reply_text("Kullanım: /analiz BTC  (veya /analiz ETH/USDT ek talimat)")
    sym = _symbol(context.args[0])
    extra = " ".join(context.args[1:])
    await update.message.reply_text(f"🔎 {sym} analiz ediliyor: grafikler, haberler, kitaplar… (birkaç dakika)")
    path = await asyncio.to_thread(lambda: agent.analyze(sym, _kb(), extra))
    await send_report(context.bot, update.effective_chat.id, path, f"{sym} analizi")


@guarded
async def haberler(update: Update, context: ContextTypes.DEFAULT_TYPE):
    def work():
        kb = _kb()
        news.collect(kb)
        return kb.recent_news(limit=20, keyword=" ".join(context.args) or None)
    rows = await asyncio.to_thread(work)
    if not rows:
        return await update.message.reply_text("Haber bulunamadı.")
    try:
        text = await asyncio.to_thread(agent.brief_news, rows, "📰 Son haberler — yorumum")
    except Exception:
        log.exception("haber yorumu hatası")
        text = "📰 Son haberler\n" + "\n".join(f"• {agent._short(r['baslik'], 90)}" for r in rows[:10])
    await update.message.reply_text(text)


@guarded
async def ogren(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🧠 Tahminler puanlanıyor…")
    n = await asyncio.to_thread(lambda: learning.learn_all(_kb()))
    if n:
        msg = f"{n} kapanan sinyal/tahminden ders çıkarıldı. Kurallar güncellendi, /kurallar ile bakın."
    else:  # kapanan işlem yoksa okunan kitaplara göre güncelle
        async with _playbook_lock:
            changed = await asyncio.to_thread(lambda: learning.update_playbook(_kb(), from_books=True))
        msg = ("Henüz kapanan işlem yok. " + ("📘 Kurallarımı okuduğum kitaplara göre güncelledim: /kurallar"
                                               if changed else "Okunmuş kitap da yok."))
    await update.message.reply_text(msg)
    await update.message.reply_text("🎯 Ücretsiz planların stop/hedef ayarlarını düşünüyorum…")
    def tune():
        kb = _kb()
        rule_params.review_stops(kb)
        free = rule_params.self_tune(kb)
        return free, learning.tune_rule_params(kb, force=True)
    free, note = await asyncio.to_thread(tune)
    if free:
        await update.message.reply_text(f"🧠 Tecrübeden öğrendim: {free}")
    await update.message.reply_text(f"🧠 {note}\nGüncel ayarlar: /ogrendiklerim")


@guarded
async def kurallar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text((_kb().playbook() or "Boş")[:MAX_MSG])


@guarded
async def istatistik(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = _kb()
    ss = kb.signal_stats()
    lines = [f"Açık sinyal: {len(kb.open_signals())} · Girilmeden iptal: {ss['girilmeden_iptal']}"]
    if ss["kapanan_sinyal"]:
        for name, v in ss.items():
            if isinstance(v, dict):
                lines.append(f"{name}: {v['adet']} sinyal · kazanma %{v['kazanma_%']} · ortalama {v['ortalama_R']:+}R · toplam {v['toplam_R']:+}R")
        lines.append("(1R = stop'a kadar olan risk. Toplam R > 0 ise sinyaller toplamda kârlı.)")
    else:
        lines.append("Henüz kapanan sinyal yok.")
    s = kb.stats()
    if not s.get("degerlendirilen"):
        return await update.message.reply_text("\n".join(lines))
    await update.message.reply_text("\n".join(lines) + "\n\nTek coin tahminleri:\n" +
        f"Puanlanan tahmin: {s['degerlendirilen']}\n"
        f"Yön isabeti: %{s['yon_isabeti_%']}\n"
        f"Önce hedefe ulaşan: %{s['hedef_once_%']} · önce stop olan: %{s['stop_once_%']}\n"
        f"Brier skoru: {s['brier_skoru']} (0 mükemmel, 0.25 yazı-tura)"
    )


async def run_scan(bot, chat_ids, mode: str) -> None:
    if _scan_lock.locked():
        for c in chat_ids:
            await bot.send_message(chat_id=c, text="Başka bir tarama sürüyor, bitince tekrar deneyin.")
        return
    async with _scan_lock:
        report, sigs = await asyncio.to_thread(lambda: agent.find_opportunities(_kb(), mode))
    for c in chat_ids:
        await bot.send_message(chat_id=c, text=f"🔍 {scanner.MODES[mode]['ad']} taraması\n{agent.short_summary(report, 12)}")
        for sig in sigs:
            await bot.send_message(chat_id=c, text=agent.signal_text(sig), reply_markup=_keyboard(entry_buttons(sig["id"])))


@guarded
async def firsat(update: Update, context: ContextTypes.DEFAULT_TYPE):
    mode = (context.args[0].lower() if context.args else "orta")
    if mode not in scanner.MODES:
        return await update.message.reply_text("Kullanım: /firsat [kisa|orta|uzun]")
    await update.message.reply_text(
        f"🔍 {scanner.MODES[mode]['ad']}: bütün piyasa taranıyor, en iyi adaylar inceleniyor… (5-10 dakika)")
    await run_scan(context.bot, [update.effective_chat.id], mode)


@guarded
async def sinyaller(update: Update, context: ContextTypes.DEFAULT_TYPE):
    sigs = _kb().open_signals()
    if not sigs:
        return await update.message.reply_text("Takipte sinyal yok. /firsat ile tarama yapın.")
    lines = []
    for s in sigs:
        state = "⏳ giriş bölgesi bekleniyor" if s["durum"] == "bekliyor" else (
            "🟢 bölgede/aktif" + (" (hedef 1 alındı, stop girişte)" if s["tp1_vuruldu"] else ""))
        you = {"girdi": f" · 👤 SEN GİRDİN ({tracker.fmt(s['kullanici_giris'])})" if s.get("kullanici_giris") else " · 👤 SEN GİRDİN",
               "girmedi": " · girmedin"}.get(s.get("kullanici"), "")
        side = "📉 SHORT" if s.get("yon") == "short" else "📈 LONG"
        lines.append(
            f"#{s['id']} {side} {s['sembol']} ({s['zaman_dilimi']}) — {state}{you}\n"
            f"  giriş {tracker.fmt(s['giris_alt'])}-{tracker.fmt(s['giris_ust'])} · stop {tracker.fmt(s['stop_guncel'])}"
            f" · H1 {tracker.fmt(s['hedef1'])} · H2 {tracker.fmt(s['hedef2'])}")
    await update.message.reply_text("\n".join(lines)[:MAX_MSG])


@guarded
async def iptal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].lstrip("#").isdigit():
        return await update.message.reply_text("Kullanım: /iptal 12")
    sid = int(context.args[0].lstrip("#"))
    kb = _kb()
    s = kb.signal(sid)
    if not s or s["durum"] not in ("bekliyor", "aktif"):
        return await update.message.reply_text("Bu numarada açık sinyal yok.")
    kb.update_signal(sid, durum="iptal", sonuc="kullanici_iptal", cikis_zamani=tracker.now_iso())
    await update.message.reply_text(f"#{sid} {s['sembol']} takipten çıkarıldı (istatistiğe sayılmaz).")


def mark_entered(sid: int, price: float | None = None) -> str:
    """Kullanıcı 'girdim' dedi: pozisyonu kişisel takibe al."""
    kb = _kb()
    s = kb.signal(sid)
    if not s or s["durum"] not in ("bekliyor", "aktif"):
        return f"#{sid} artık açık değil (kapanmış ya da iptal)."
    live = market_data.last_price(s["sembol"])
    if price and abs(price / live - 1) > 0.3:
        return (f"⚠️ {tracker.fmt(price)} şu anki fiyattan ({tracker.fmt(live)}) çok farklı, "
                f"yazım hatası olabilir (sıfır sayısına bak). Doğrusunu yaz: /giris {sid} fiyat")
    price = price or live
    upd = {"kullanici": "girdi", "kullanici_giris": price}
    if s["durum"] == "bekliyor":  # bölgeye gelmeden girdiyse onun fiyatından başlat
        upd |= {"durum": "aktif", "giris_fiyati": price, "giris_zamani": tracker.now_iso()}
    kb.update_signal(sid, **upd)
    short = s.get("yon") == "short"
    warn = ""
    if (short and live >= s["stop_guncel"]) or (not short and live <= s["stop_guncel"]):
        warn = "\n⚠️ Fiyat şu an stop seviyesinin ötesinde! Pozisyonu hemen kapatmanı öneririm."
    return (f"✅ Tamam, #{sid} {s['sembol']} {'SHORT' if short else 'LONG'} pozisyonun takipte.\n"
            f"Giriş: {tracker.fmt(price)} · 🛑 Stop: {tracker.fmt(s['stop_guncel'])} · "
            f"🎯 {tracker.fmt(s['hedef1'])} / {tracker.fmt(s['hedef2'])}\n"
            f"Zamanı gelince 'ŞİMDİ SAT/KAPAT' veya 'ŞİMDİ STOP OL' yazacağım. "
            f"Giriş fiyatın farklıysa: /giris {sid} fiyat{warn}")


def half_closed(sid: int) -> str:
    """Hedef 1'de yarısını kapattı: kalan yarı takipte (hesap zaten yarı kapanmış gibi yapılıyor)."""
    kb = _kb()
    s = kb.signal(sid)
    if not s or s["durum"] != "aktif":
        return f"#{sid} zaten kapalı."
    o = portfolio.open_pnl(s, portfolio.simulate(portfolio.closed_rows(kb), portfolio.start_balance(kb))["kasa"], None)
    cebe = f"💰 Sanal kasa: yarısından {o['cebe']:+.2f}$ cebe kondu (işlem bitince kasaya eklenir)\n" if o["cebe"] is not None else ""
    return (f"👍 Yarısı cebinde. #{sid} {s['sembol']} kalan yarı takipte.\n{cebe}"
            f"🛑 Stop artık girişte: {tracker.fmt(s['stop_guncel'])} (zarar etmez, en kötü başa baş)\n"
            f"🎯 Hedef 2: {tracker.fmt(s['hedef2'])} · Gelince 'ŞİMDİ KAPAT' yazacağım.")


def mark_exited(sid: int) -> str:
    kb = _kb()
    s = kb.signal(sid)
    if not s or s["durum"] not in ("bekliyor", "aktif"):
        return f"#{sid} zaten kapalı."
    price = market_data.last_price(s["sembol"])
    upd = tracker.manual_close(s, price)
    kb.update_signal(sid, **upd)
    entry = s.get("kullanici_giris") or s.get("giris_fiyati")
    pnl = ""
    if entry:
        pct = (price / entry - 1) * 100 * (-1 if s.get("yon") == "short" else 1)
        pnl = f" · sonuç {pct:+.2f}%"
    extra = ""
    if s.get("kullanici") == "girdi" and upd.get("durum") == "kapandi":
        extra = portfolio.virtual_line(kb, sid)
    return f"🚪 #{sid} {s['sembol']} kapatıldı ({tracker.fmt(price)}){pnl}. Takipten çıkardım.{extra}"


@guarded
async def giris(update: Update, context: ContextTypes.DEFAULT_TYPE):
    a = [x.lstrip("#").replace(",", ".") for x in context.args]
    if not a or not a[0].isdigit():
        return await update.message.reply_text("Kullanım: /giris 12  veya  /giris 12 56.43 (giriş fiyatın)")
    price = float(a[1]) if len(a) > 1 else None
    await update.message.reply_text(await asyncio.to_thread(mark_entered, int(a[0]), price))


@guarded
async def cikis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not context.args or not context.args[0].lstrip("#").isdigit():
        return await update.message.reply_text("Kullanım: /cikis 12")
    await update.message.reply_text(await asyncio.to_thread(mark_exited, int(context.args[0].lstrip("#"))))


async def on_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    q = update.callback_query
    if not update.effective_user or update.effective_user.id not in ALLOWED:
        return await q.answer("Yetkiniz yok.")
    await q.answer()
    try:
        action, sid = q.data.split(":")
        sid = int(sid)
        if action == "g":
            text = await asyncio.to_thread(mark_entered, sid)
        elif action == "n":
            kb = _kb()
            kb.update_signal(sid, kullanici="girmedi")
            text = f"👍 #{sid} girmedin. Sessizce izleyip sadece sonucu (öğrenmek için) bildireceğim."
        elif action == "c":
            text = await asyncio.to_thread(mark_exited, sid)
        elif action == "h":
            text = half_closed(sid)
        else:
            return
        keep = _keyboard([("🚪 Kalanı da kapattım", f"c:{sid}")]) if action == "h" else None
        await q.edit_message_reply_markup(reply_markup=keep)
    except Exception as exc:
        log.exception("buton hatası")
        text = f"⚠️ Hata: {exc}"
    await q.message.reply_text(text)


@guarded
async def piyasa(update: Update, context: ContextTypes.DEFAULT_TYPE):
    o = await asyncio.to_thread(market_overview.overview)
    lines = ["🌍 Piyasa genel görünüm"]
    if isinstance(o.get("korku_acgozluluk"), dict):
        f = o["korku_acgozluluk"]
        lines.append(f"Korku/Açgözlülük: {f['bugun']} · dün {f['dun']} · geçen hafta {f['gecen_hafta']}")
    if isinstance(o.get("genel_piyasa"), dict):
        g = o["genel_piyasa"]
        lines.append(f"Toplam piyasa değeri: ${g['toplam_piyasa_degeri_usd']/1e12:.2f} trilyon ({g['24s_degisim_%']:+}% 24s)")
        lines.append(f"BTC hakimiyeti: %{g['btc_hakimiyeti_%']} · ETH: %{g['eth_hakimiyeti_%']}")
    if isinstance(o.get("trend_coinler"), list):
        lines.append("Trend coinler: " + ", ".join(o["trend_coinler"]))
    if isinstance(o.get("fonlama_oranlari"), dict):
        lines.append("Fonlama: " + " · ".join(f"{k} {v}" for k, v in o["fonlama_oranlari"].items()))
    for k, v in o.items():
        if isinstance(v, str):
            lines.append(f"⚠️ {k}: {v}")
    await update.message.reply_text("\n".join(lines))


@guarded
async def kaynaklar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not news.feed_status:
        await update.message.reply_text("Kaynaklar kontrol ediliyor…")
        await asyncio.to_thread(lambda: news.collect(_kb()))
    ok = sorted(n for n, (good, _, _) in news.feed_status.items() if good)
    bad = sorted((n, m) for n, (good, m, _) in news.feed_status.items() if not good)
    text = f"✅ Çalışan ({len(ok)}): " + ", ".join(ok)
    if bad:
        text += f"\n\n❌ Çalışmayan ({len(bad)}):\n" + "\n".join(f"• {n}: {m}" for n, m in bad)
    await update.message.reply_text(text[:MAX_MSG])


_news_initialized = False


async def news_job(context: ContextTypes.DEFAULT_TYPE):
    """Haberleri sık tara; önemli yeni haberleri SON DAKİKA olarak gönder."""
    global _news_initialized
    try:
        new = await asyncio.to_thread(lambda: news.collect(_kb()))
    except Exception:
        log.exception("haber hatası")
        return
    if not _news_initialized:  # ilk turda biriken eski haberlerle bildirim yağdırma
        _news_initialized = True
        return
    hot = news.breaking(new)
    if hot:
        try:
            if saver_on() or not claude_ok():
                raise RuntimeError("tasarruf modu / kredi yok")
            text = await asyncio.to_thread(agent.brief_news, hot)
        except Exception:  # kredi yoksa / hata olursa kısa başlık listesi
            if not saver_on():
                log.exception("haber yorumu hatası")
            text = "🚨 SON DAKİKA\n" + "\n".join(f"• {agent._short(it['baslik'], 90)}" for it in hot[:4])
        await broadcast(context.bot, text)
    if hot:
        try:
            await news_reaction(context.bot, hot)
        except Exception:
            log.exception("haber tepkisi hatası")


_bases: tuple[float, set[str]] = (0.0, set())


def _tradable_bases() -> set[str]:
    global _bases
    if time.time() - _bases[0] > 6 * 3600 or not _bases[1]:
        _bases = (time.time(), {s.split("/")[0] for s in scanner.universe(limit=400)})
    return _bases[1]


def _budget_left(kb: KnowledgeBase) -> int:
    return (SAVER_MAX_DAY if saver_on() else MAX_ANALYSES_DAY) - kb.calls_since(_since(24))


async def news_reaction(bot, items: list[dict]) -> None:
    """Son dakikada geçen coinler: pozisyon varsa uyar ve yeniden değerlendir; yoksa fırsat olarak incele."""
    bases = await asyncio.to_thread(_tradable_bases)
    kb = _kb()
    open_by_sym = {s["sembol"]: s for s in kb.open_signals()}
    mode = INSTANT_MODES[0] if INSTANT_MODES else "orta"
    todo: list[tuple[str, str, str]] = []  # (sembol, başlık, not)
    for it in items:
        for base in sorted(news.coins_in(it["baslik"], bases)):
            sym = f"{base}/USDT"
            s = open_by_sym.get(sym)
            if s and s.get("kullanici") == "girdi":
                await broadcast(bot, f"⚠️ POZİSYONUN HAKKINDA HABER — #{s['id']} {sym} "
                                     f"({'SHORT' if s.get('yon') == 'short' else 'LONG'})\n{it['baslik']}\n"
                                     "Haberi grafikle birlikte inceliyorum, birazdan ne yapman gerektiğini yazacağım.")
                todo.append((sym, it["baslik"],
                             f"Kullanıcının {sym} için açık {s.get('yon', 'long').upper()} pozisyonu var (#{s['id']}, giriş "
                             f"{s.get('kullanici_giris')}, stop {s['stop_guncel']}). Yeni sinyal verme. Haberin pozisyona etkisini "
                             "değerlendir ve raporun İLK satırına açıkça 'KARAR: ŞİMDİ KAPAT' ya da 'KARAR: POZİSYONU KORU' yaz."))
            elif not s and not saver_on() and kb.analyses_since(_since(COOLDOWN_HOURS), sym) == 0:
                todo.append((sym, it["baslik"], f"Tetikleyen haber: {it['baslik']} ({it['url']})"))
    seen = set()
    for sym, title, note in todo[:3]:
        if sym in seen or _budget_left(kb) <= 0:
            continue
        seen.add(sym)
        await analyze_candidates(bot, mode, sym_list=[sym], tetik="haber", not_=note)


async def analyze_candidates(bot, mode: str, cands: list[dict] | None = None, sym_list: list[str] | None = None,
                             tetik: str = "anlik", not_: str = "") -> bool:
    """Belirli adayları Claude'a incelet; çıkan sinyalleri butonlarla gönder. Claude çalışamadıysa False."""
    if _scan_lock.locked() or not claude_ok():
        return False
    async with _scan_lock:
        def work():
            cs = cands or scanner.scan("kisa" if mode == "pump" else mode, symbols=sym_list, top=2, min_score=-99)
            if not cs:
                return None, []
            return agent.find_opportunities(_kb(), mode, candidates=cs, tetik=tetik, not_=not_)
        try:
            report, sigs = await asyncio.to_thread(work)
        except Exception as exc:
            if is_credit_error(exc):
                await mark_credit_out(bot)
            else:
                log.exception("inceleme hatası")
            return False
    if report is None:
        return True
    head = {"anlik": "⚡ ANLIK FIRSAT", "pump": "🚀 PUMP/DUMP İNCELEMESİ"}.get(tetik, "📰 HABER + ANALİZ")
    if sigs or tetik in ("haber", "pump"):
        await broadcast(bot, f"{head}\n{agent.short_summary(report, 10)}")
    for sig in sigs:
        await broadcast(bot, agent.signal_text(sig), entry_buttons(sig["id"]))
    return True


PUMP_SECONDS = int(os.getenv("ANALIST_PUMP_SANIYE", "60"))


async def pump_job(context: ContextTypes.DEFAULT_TYPE):
    """Dakikada bir: sert yükselen/düşen coinleri yakala, hemen bildir, Claude'a incelet."""
    try:
        hits = await asyncio.to_thread(pump.poll)
    except Exception:
        log.exception("pump tarama hatası")
        return
    if not hits:
        return
    kb = _kb()
    open_syms = {s["sembol"] for s in kb.open_signals()}
    for h in hits[:3]:
        icon = "🚀 PUMP" if h["tur"] == "pump" else "💥 DUMP"
        if h["sembol"] in open_syms:
            continue
        can_analyze = claude_ok() and _budget_left(kb) > 0 and kb.analyses_since(_since(2), h["sembol"]) == 0
        ch = lambda v: "—" if v is None else f"{v:+.1f}%"  # noqa: E731
        head = (f"{icon} {h['sembol']}: 5 dk {ch(h['degisim_5dk'])} · 15 dk {ch(h['degisim_15dk'])} "
                f"· fiyat {tracker.fmt(h['fiyat'])}\n")
        if can_analyze:
            await broadcast(context.bot, head + "🔎 İnceliyorum: kâr fırsatı var mı, long mu short mu…")
            note = (f"Hareket: {json.dumps(h, ensure_ascii=False)}. Fiyat 5 dakikada %{h['degisim_5dk']}, "
                    f"15 dakikada %{h['degisim_15dk']} değişti.")
            if await analyze_candidates(context.bot, "pump", sym_list=[h["sembol"]], tetik="pump", not_=note):
                return  # dakikada en fazla bir inceleme
            # Claude çalışamadı (kredi vb.): aşağıda ücretsiz kural planına düş
        # Claude hakkı yok: öğrenilmiş kurallarla ücretsiz plan
        def rule():
            cands = scanner.scan("kisa", symbols=[h["sembol"]], top=2, min_score=-99)
            want = "long" if h["tur"] == "pump" else "short"
            c = next((x for x in cands if x["yon"] == want), None)
            if not c:
                return ("veri alınamadı", None)
            k = _kb()
            stats = k.setup_stats(pump.setup_key(h, c))
            ok, _, lesson = pump.judge(stats)
            if not ok:
                return lesson  # geçmişte zarar ettiren kurulum: öğrendi, plan vermiyor
            why: list[str] = []
            plan = pump.plan_from(h, c, bool(market_data.futures_symbol(h["sembol"])), stats,
                                  rule_params.load(k), why)
            if not plan:
                return (why[0] if why else "kurallarıma uymadı", c)
            plan["bitis"] = (datetime.now(timezone.utc) + timedelta(hours=plan.pop("_sure_saat"))).isoformat(timespec="seconds")
            return k.signal(k.add_signal(**plan))
        try:
            sig = await asyncio.to_thread(rule)
        except Exception:
            log.exception("kural planı hatası")
            sig = None
        if isinstance(sig, str):
            await broadcast(context.bot, head + f"🧠 Öğrendim: {sig}. Kovalamayın.")
        elif isinstance(sig, tuple):
            reason, c = sig
            seen = ""
            if c:
                good = [n for n in c["nedenler"] if "düşüşte" not in n and "yükselişte" not in n][:2]
                seen = (f"\n📊 5 dk ve 1 saatlik grafiğe baktım · 1 saatlik: {c.get('ust_trend') or '?'}"
                        + (f" · {', '.join(good)}" if good else ""))
            yon = "LONG" if h["tur"] == "pump" else "SHORT"
            await broadcast(context.bot, head + f"🤚 {yon} için plan yok: {reason}.{seen}\n"
                            f"Yani: şimdi girme, {'zirveyi' if yon == 'LONG' else 'dibi'} kovalamak riskli.")
        elif sig:
            await broadcast(context.bot, head + "Claude hakkım bitti; kurallarımla plan çıkardım (düşük güven, en fazla 2x):")
            await broadcast(context.bot, agent.signal_text(sig), entry_buttons(sig["id"]))
            open_syms.add(h["sembol"])
        else:
            await broadcast(context.bot, head + "Plan çıkaramadım. Kovalamayın.")


RULE_PLANS_PER_DAY = int(os.getenv("ANALIST_KURAL_PLAN_GUN", "6"))


async def rule_plans(bot, cands: list[dict]) -> None:
    """Claude'suz kısa süreli planlar (günde en fazla RULE_PLANS_PER_DAY)."""
    def work():
        kb = _kb()
        made = kb.db.execute("SELECT COUNT(*) FROM sinyaller WHERE mod='kural' AND olusturma >= ?",
                             (_since(24),)).fetchone()[0]
        out = []
        for c in cands:
            if made >= RULE_PLANS_PER_DAY:
                break
            hit = {"sembol": c["sembol"], "tur": "anlik", "fiyat": c["ana"]["fiyat"]}
            stats = kb.setup_stats(pump.setup_key(hit, c))
            plan = pump.plan_from(hit, c, bool(market_data.futures_symbol(c["sembol"])), stats, rule_params.load(kb))
            if not plan:
                continue
            plan["bitis"] = (datetime.now(timezone.utc) + timedelta(hours=plan.pop("_sure_saat"))).isoformat(timespec="seconds")
            out.append(kb.signal(kb.add_signal(**plan)))
            made += 1
        return out
    try:
        sigs = await asyncio.to_thread(work)
    except Exception:
        log.exception("kural planı hatası")
        return
    for sig in sigs:
        await broadcast(bot, "⚡ ANLIK FIRSAT (ücretsiz kural planı, düşük güven)")
        await broadcast(bot, agent.signal_text(sig), entry_buttons(sig["id"]))


async def instant_job(context: ContextTypes.DEFAULT_TYPE):
    """Sık ve ucuz kural taraması; yalnız çok güçlü adayları (günlük sınır dahilinde) Claude'a gönderir."""
    if _scan_lock.locked():
        return
    try:
        for mode in INSTANT_MODES:
            cands = await asyncio.to_thread(lambda: scanner.scan(mode, top=6, min_score=INSTANT_THRESHOLD))
            kb = _kb()
            open_syms = {s["sembol"] for s in kb.open_signals()}
            fresh, seen = [], set()
            for c in cands:
                if c["sembol"] in open_syms or c["sembol"] in seen:
                    continue
                if kb.analyses_since(_since(COOLDOWN_HOURS), c["sembol"]):
                    continue
                seen.add(c["sembol"])
                fresh.append(c)
            budget = max(0, _budget_left(kb)) if claude_ok() else 0
            if fresh and budget:
                log.info("anlık adaylar: %s", [(c["sembol"], c["yon"], c["puan"]) for c in fresh[:2]])
                if await analyze_candidates(context.bot, mode, cands=fresh[:min(2, budget)], tetik="anlik"):
                    continue
            if fresh and mode == "kisa":  # Claude yok/hak bitti: ücretsiz kural planı
                await rule_plans(context.bot, fresh[:2])
    except Exception:
        log.exception("anlık tarama hatası")


def _version() -> str:
    try:
        return subprocess.run(["git", "-C", str(config.ROOT), "log", "-1", "--format=%h · %cd · %s",
                               "--date=format:%d.%m.%Y %H:%M"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or "bilinmiyor"
    except Exception:
        return "bilinmiyor"


@guarded
async def sanal(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = _kb()
    if context.args:
        try:
            amount = float(context.args[0].replace(",", ".").replace("$", ""))
            assert 10 <= amount <= 1_000_000
        except (ValueError, AssertionError):
            return await update.message.reply_text("Kullanım: /sanal  veya  /sanal 500 (başlangıç kasası, dolar)")
        kb.set_setting(portfolio.START_KEY, str(amount))
    start = portfolio.start_balance(kb)
    mine = portfolio.simulate(portfolio.closed_rows(kb, only_user=True), start)
    allb = portfolio.simulate(portfolio.closed_rows(kb, only_user=False), start)

    def block(title: str, r: dict) -> list[str]:
        if not r["islem"]:
            return [f"{title}: henüz kapanan işlem yok."]
        icon = "🟢" if r["kar"] >= 0 else "🔴"
        out = [f"{title}:",
               f"{icon} {r['baslangic']:.0f}$ → {r['kasa']:.2f}$ ({r['kar']:+.2f}$, {r['kar_%']:+.1f}%)",
               f"{r['islem']} işlem · {r['kazanan']} kazanç · en büyük düşüş %{r['en_buyuk_dusus_%']}"]
        if r["en_iyi"]:
            out.append(f"En iyi: #{r['en_iyi']['id']} {r['en_iyi']['sembol']} {r['en_iyi']['kar']:+.2f}$ · "
                       f"En kötü: #{r['en_kotu']['id']} {r['en_kotu']['sembol']} {r['en_kotu']['kar']:+.2f}$")
        return out

    open_mine = [s for s in kb.open_signals() if s.get("kullanici") == "girdi"]
    lines = [f"💼 SANAL KASA (gerçek para yok · başlangıç {start:.0f}$)", ""]
    lines += block("👤 'Girdim' dediğin işlemler", mine)
    lines += [""] + block("🤖 Botun bütün sinyallerine girseydin", allb)
    if open_mine:
        lines.append("\n⏳ Açık pozisyonların (kapanınca kasaya eklenir):")
        for s in open_mine:
            try:
                price = await asyncio.to_thread(market_data.last_price, s["sembol"])
            except Exception:
                price = None
            lines.append("• " + portfolio.open_line(kb, s, price))
    lines.append("\nHesap: botun önerdiği teminat ve kaldıraç, %0,1 komisyon dahil. Başlangıcı değiştir: /sanal 500")
    await update.message.reply_text("\n".join(lines))


@guarded
async def ogrendiklerim(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = _kb()
    o = kb.learned_summary()
    lines = ["🧠 Şimdiye kadar öğrendiklerim (sunucuda kayıtlı, güncellemede silinmez):",
             f"📚 {o['kitap']} kitap → {o['kitap_dersi']} ders",
             f"🔁 {o['kapanan_sinyal']} kapanan deneme → {o['hata_dersi']} tecrübe dersi",
             f"📊 {o['rapor']} analiz raporu · 📰 {o['haber']} haber",
             f"⏳ Şu an takipte: {o['acik_sinyal']} sinyal"]
    lines.append(f"🎯 {o['stop_incelemesi']} stop incelemesi → {o['ayar_degisikligi']} ayar değişikliği")
    lines.append("\nÜcretsiz planlarda şu an kullandığım ayarlar (kendim öğreniyorum):\n" + rule_params.describe(rule_params.load(kb)))
    last = kb.db.execute("SELECT icerik, olusturma FROM notlar WHERE tur='ayar_degisikligi' ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        lines.append(f"Son değişiklik ({agent._tr_time(last[1])}): {agent._short(last[0], 300)}")
    setups = [x for x in kb.setup_stats() if x["n"]][:6]
    if setups:
        lines.append("\nKurulum türlerine göre sonuçlar (ücretsiz kural planları):")
        for x in setups:
            mark = "✅" if x["ort_r"] > 0 else "❌"
            lines.append(f"{mark} {x['kurulum'].replace('kural|', '')}: {x['n']} deneme, %{x['kazanan'] * 100 // x['n']} kazanç, {x['ort_r']:+}R")
        lines.append(f"(En az {pump.MIN_SAMPLES} denemede zarar ettiren türleri artık önermiyorum.)")
    lines.append("\nKurallarım: /kurallar")
    await update.message.reply_text("\n".join(lines))


@guarded
async def tasarruf(update: Update, context: ContextTypes.DEFAULT_TYPE):
    arg = (context.args[0].lower() if context.args else "")
    if arg in ("ac", "aç", "acik", "on"):
        SAVER_FILE.parent.mkdir(parents=True, exist_ok=True)
        SAVER_FILE.touch()
    elif arg in ("kapat", "kapali", "off"):
        SAVER_FILE.unlink(missing_ok=True)
    kb = _kb()
    used = kb.calls_since(_since(24))
    if saver_on():
        text = (f"💰 Tasarruf modu AÇIK.\n"
                f"• Anlık fırsat incelemesi: günde en fazla {SAVER_MAX_DAY} (son 24 saatte {used})\n"
                "• 4 saatlik otomatik tam tarama: kapalı\n"
                "• Haberler: yorumsuz kısa başlık (ücretsiz)\n"
                "• Pozisyonundaki coinle ilgili haber: yine incelenir\n"
                "• Fiyat takibi, GİR / SAT / STOP mesajları: aynen çalışır (ücretsiz)\n"
                "Kapatmak için: /tasarruf kapat")
    else:
        text = (f"Tasarruf modu KAPALI. Günde en fazla {MAX_ANALYSES_DAY} anlık inceleme (son 24 saatte {used}), "
                "otomatik tarama ve haber yorumu açık.\nAçmak için: /tasarruf ac")
    await update.message.reply_text(text)


@guarded
async def surum(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(f"Çalışan sürüm: {_version()}")


@guarded
async def guncelle(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Kurulum betiğini bot servisinin dışında (systemd-run) çalıştırır; betik sonunda botu yeniden başlatır."""
    UPDATE_MARKER.parent.mkdir(parents=True, exist_ok=True)
    UPDATE_MARKER.write_text(str(update.effective_chat.id))
    cmd = f"curl -fsSL {UPDATE_URL} | bash > {UPDATE_LOG} 2>&1"
    try:
        subprocess.run(["systemd-run", f"--unit=kripto-guncelle-{int(time.time())}", "--collect",
                        "/bin/bash", "-c", cmd], check=True, capture_output=True, text=True, timeout=30)
    except Exception as exc:
        UPDATE_MARKER.unlink(missing_ok=True)
        return await update.message.reply_text(f"⚠️ Güncelleme başlatılamadı: {exc}")
    await update.message.reply_text(
        f"🔄 Güncelleniyor (şu anki sürüm: {_version()}).\n"
        "2-6 dakika içinde bot yeniden başlayıp size haber verecek. "
        "10 dakikada mesaj gelmezse /guncelleme_log yazın.")


@guarded
async def guncelleme_log(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        lines = open(UPDATE_LOG, encoding="utf-8", errors="ignore").read().splitlines()[-25:]
        await update.message.reply_text("Son güncelleme kaydı:\n" + "\n".join(lines)[-MAX_MSG:])
    except FileNotFoundError:
        await update.message.reply_text("Henüz güncelleme kaydı yok.")


COMMANDS = [
    ("start", "Botun yaptıkları ve bütün komutlar"),
    ("firsat", "Bütün piyasada fırsat ara (orta vade)"),
    ("sinyaller", "Takipteki sinyaller ve pozisyonların"),
    ("sanal", "Sanal kasa: girseydin ne kazanırdın"),
    ("giris", "İşleme girdim: /giris 12 56.4"),
    ("cikis", "İşlemden çıktım: /cikis 12"),
    ("iptal", "Sinyali takipten çıkar: /iptal 12"),
    ("analiz", "Tek coin analizi: /analiz BTC"),
    ("haberler", "Son haberlerin kısa yorumu"),
    ("piyasa", "Korku endeksi, BTC hakimiyeti, fonlama"),
    ("istatistik", "Kazanma oranı ve kâr/zarar"),
    ("tasarruf", "Kredi koruma: /tasarruf ac veya kapat"),
    ("ogrendiklerim", "Öğrendikleri: kitaplar, denemeler, sonuçlar"),
    ("kurallar", "Botun öğrendiği kurallar"),
    ("ogren", "Kapanan işlemlerden ders çıkar"),
    ("kaynaklar", "Haber kaynaklarının durumu"),
    ("guncelle", "Yeni sürümü kur"),
    ("surum", "Çalışan sürüm"),
    ("kimlik", "Telegram kimliğin"),
]


async def on_startup(app: Application) -> None:
    try:  # Telegram'daki "/" menüsünde komutlar açıklamalarıyla görünsün
        await app.bot.set_my_commands([BotCommand(c, d) for c, d in COMMANDS])
    except Exception:
        log.exception("komut menüsü ayarlanamadı")
    if UPDATE_MARKER.exists():
        try:
            chat_id = int(UPDATE_MARKER.read_text().strip())
            await app.bot.send_message(chat_id=chat_id, text=f"✅ Güncelleme tamam. Yeni sürüm: {_version()}")
        except Exception:
            log.exception("güncelleme bildirimi gönderilemedi")
        UPDATE_MARKER.unlink(missing_ok=True)


async def track_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        msgs = await asyncio.to_thread(lambda: tracker.check(_kb()))
    except Exception:
        log.exception("takip hatası")
        return
    for m in msgs:
        await broadcast(context.bot, m["text"], m["buttons"])


async def learn_job(context: ContextTypes.DEFAULT_TYPE):
    # 1) Ücretsiz: stop olan işlemlerden sonra fiyat ne yaptı? Gerekirse stop ayarını kendisi değiştirir.
    def free():
        kb = _kb()
        rule_params.review_stops(kb)
        return rule_params.self_tune(kb)
    try:
        note = await asyncio.to_thread(free)
        if note:
            await broadcast(context.bot, f"🧠 Tecrübeden öğrendim: {note}")
    except Exception:
        log.exception("ücretsiz öğrenme hatası")
    if not claude_ok():
        return
    # 2) Claude (günde bir): kitaplar + tecrübe ile ücretsiz planların ayarlarına karar ver
    try:
        note = await asyncio.to_thread(lambda: learning.tune_rule_params(_kb()))
        if note:
            await broadcast(context.bot, f"🧠 Kural ayarlarımı düşündüm (kitaplar + denemeler):\n{note}")
    except Exception as exc:
        if is_credit_error(exc):
            await mark_credit_out(context.bot)
            return
        log.exception("ayar öğrenme hatası")
    def work():
        kb = _kb()
        library.read_library(kb)
        return learning.learn_all(kb)
    try:
        n = await asyncio.to_thread(work)
        if n:
            for c in ALLOWED:
                await context.bot.send_message(chat_id=c, text=f"🧠 {n} sonuçtan ders çıkardım ve kurallarımı güncelledim. /kurallar")
    except Exception as exc:
        if is_credit_error(exc):
            await mark_credit_out(context.bot)
        else:
            log.exception("öğrenme hatası")


async def scan_job(context: ContextTypes.DEFAULT_TYPE):
    if saver_on() or not claude_ok():
        return
    try:
        await run_scan(context.bot, list(ALLOWED), context.job.data)
    except Exception as exc:
        log.exception("otomatik tarama hatası")
        for c in ALLOWED:
            await context.bot.send_message(chat_id=c, text=f"⚠️ Otomatik tarama başarısız: {exc}")


@guarded
async def kitap(update: Update, context: ContextTypes.DEFAULT_TYPE):
    doc = update.message.document
    name = Path(doc.file_name or "kitap.pdf").name
    if Path(name).suffix.lower() not in library.SUPPORTED:
        return await update.message.reply_text("Yalnızca PDF, TXT veya MD gönderin.")
    config.LIBRARY_DIR.mkdir(parents=True, exist_ok=True)
    dest = config.LIBRARY_DIR / name
    tg_file = await context.bot.get_file(doc.file_id)  # Telegram bot sınırı: 20 MB
    await tg_file.download_to_drive(dest)
    await update.message.reply_text(f"📚 {name} okunuyor… Uzun kitaplar 10-30 dakika sürebilir.")
    lessons = await asyncio.to_thread(lambda: library.read_book(dest, _kb()))
    await update.message.reply_text(f"✅ {name} okundu: {lessons} ders bilgi tabanına eklendi.")
    if lessons:
        async with _playbook_lock:  # aynı anda birkaç kitap gelirse sırayla güncelle
            changed = await asyncio.to_thread(lambda: learning.update_playbook(_kb(), from_books=True))
        if changed:
            await update.message.reply_text("📘 Kurallarımı bu kitaba göre güncelledim. Görmek için: /kurallar")


def main() -> None:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN ayarlı değil.")
    if not ALLOWED:
        log.warning("TELEGRAM_IZINLI_KULLANICI boş: bot yalnızca kimlik bildirecek.")
    app = Application.builder().token(TOKEN).post_init(on_startup).build()
    app.add_handler(CommandHandler(["start", "yardim", "help"], start))
    app.add_handler(CommandHandler("kimlik", kimlik))
    app.add_handler(CommandHandler("guncelle", guncelle))
    app.add_handler(CommandHandler("surum", surum))
    app.add_handler(CommandHandler("tasarruf", tasarruf))
    app.add_handler(CommandHandler("ogrendiklerim", ogrendiklerim))
    app.add_handler(CommandHandler("sanal", sanal))
    app.add_handler(CommandHandler("guncelleme_log", guncelleme_log))
    app.add_handler(CommandHandler("analiz", analiz, block=False))
    app.add_handler(CommandHandler("firsat", firsat, block=False))
    app.add_handler(CommandHandler("sinyaller", sinyaller))
    app.add_handler(CommandHandler("piyasa", piyasa, block=False))
    app.add_handler(CommandHandler("kaynaklar", kaynaklar, block=False))
    app.add_handler(CommandHandler("iptal", iptal))
    app.add_handler(CommandHandler("giris", giris, block=False))
    app.add_handler(CommandHandler("cikis", cikis, block=False))
    app.add_handler(CallbackQueryHandler(on_button, block=False))
    app.add_handler(CommandHandler("haberler", haberler, block=False))
    app.add_handler(CommandHandler("ogren", ogren, block=False))
    app.add_handler(CommandHandler(["kurallar", "playbook"], kurallar))
    app.add_handler(CommandHandler("istatistik", istatistik))
    app.add_handler(MessageHandler(filters.Document.ALL, kitap, block=False))
    if ALLOWED:
        jq = app.job_queue
        jq.run_repeating(track_job, interval=config.TRACK_SECONDS, first=10)  # sinyal takibi
        if PUMP_SECONDS > 0:
            jq.run_repeating(pump_job, interval=PUMP_SECONDS, first=60, name="pump")
        jq.run_repeating(news_job, interval=config.NEWS_MINUTES * 60, first=30)  # haber + son dakika
        jq.run_repeating(learn_job, interval=3 * 3600, first=300)   # kitap + öğrenme
        if INSTANT_MINUTES > 0 and INSTANT_MODES:
            jq.run_repeating(instant_job, interval=INSTANT_MINUTES * 60, first=180, name="anlik")
        for i, (mode, hours) in enumerate(AUTO_SCANS.items()):
            jq.run_repeating(scan_job, interval=hours * 3600, first=600 + 300 * i, data=mode, name=f"tarama-{mode}")
    log.info("Bot çalışıyor.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
