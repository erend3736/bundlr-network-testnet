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
from datetime import time as dtime
from pathlib import Path

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from . import (agent, backtest, config, funding, guard, learning, library, listing, market_data, market_overview, news, portfolio, pump,
               replay, report, rule_params, trend, watch,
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
SAVER_MAX_DAY = 0  # tasarrufta otomatik Claude incelemesi yok: işi ücretsiz kurallar yapar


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
/karne — haftalık karne (her pazar 20:00'de kendisi de gönderir)
/gecmis — geçmiş veride deneme sonuçları · /gecmis yenile — şimdi yeniden dene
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
/tasarruf ac — Claude kredisini koru (otomatik işler ücretsiz kurallarla) · /tasarruf kapat
/guncelle — yeni sürümü indir ve botu yeniden başlat
/surum — çalışan sürüm
/kimlik — Telegram kullanıcı kimliğiniz

📚 Bir PDF/TXT kitap gönderin: okuyup ders çıkarır.
🚀 Pump/dump avcısı: 20 saniyede bir bütün coinlere bakar; 1 dakikada %{p1:g}, 5 dakikada %{p5:g} ya da
   15 dakikada %{p15:g} hareket eden coini hemen bildirir ve kâr fırsatı var mı inceler (en fazla 5x kaldıraç).
💸 Fonlama (funding) oranına bakar: herkes aynı tarafa yığılmışsa o yöne girmez (toplu likidasyon riski).
📢 Binance listeleme duyurularını dakikada bir kontrol eder, yeni listelemeyi hemen haber verir.
📈 Trend takibi: büyük coinlerde (BTC, ETH, SOL…) 4 saatlik yeni kırılımda plan verir; sabit hedef yok,
   stop fiyatın arkasından gelir. Az sayıda büyük trendi yakalamaya çalışır.
💸 Funding arbitrajı (sanal cüzdan): fonlaması yüksek coinde spot al + vadeli short; fiyattan bağımsız,
   8 saatte bir fonlama toplar. /sanal'da görünür.
⚡ Anlık fırsat: {anlik}. Güçlü bir LONG veya SHORT kurulumu çıkınca hemen yazar.
🔔 Sinyalleri Binance'ten {saniye} saniyede bir izler. Fiyat giriş bölgesine gelince "GİR" yazıp
   "Girdin mi?" diye sorar. ✅ Girdim derseniz pozisyonunuzu takip eder; hedefte "ŞİMDİ SAT/KAPAT",
   stop'ta "ŞİMDİ STOP OL" mesajı atar.
⏰ Otomatik tam tarama: {otomatik}
📰 {kaynak} haber kaynağını {haber_dk} dakikada bir tarar; önemli bir gelişme olursa SON DAKİKA bildirimi atar.
   Haberde bir coin geçerse o coini haber + grafikle birlikte inceler; o coinde pozisyonunuz varsa uyarır.
   Kötü/iyi haberde 2 saat izler: grafik de teyit ederse SHORT/LONG planı verir (haber tek başına yetmez).
🛒 Kötü haberde aşırı düşüş olursa satış baskısının bittiğini grafikte görünce dipten LONG planı verir.
👀 Fırlayan coini kovalamaz: geri çekilmeyi bekler, grafik teyit ederse plan verir.
🆓 Ücretsiz planlar 3 vadede: kısa (1-6 saat), orta (1-5 gün), uzun (1-4 hafta). Geçmiş veride
   komisyon dahil zarar ettiren vadede kendiliğinden plan vermeyi bırakır.
🧯 Korumalar: art arda 3 zararda 12 saat mola · BTC sert düşerken long, yükselirken short yok ·
   geçmiş veride anlamlı biçimde zarar ettiren saatlerde işlem yok.
📼 Her gün sessizce kendi kendine öğrenir (ücretsiz): kurallarını gerçek geçmiş fiyatlarda ve kaydettiği
   geçmiş haberlerde (komisyon dahil) dener, kendi gerçek sinyallerini "şöyle olsaydı?" diye yeniden oynatır.
   Olasılıkla karar verir (1-2 sonuçla değil); yalnız bir şeyi değiştirdiğinde kısaca haber verir.
🔒 Orta vadede (1-2 gün) hedef 1'den sonra kalan yarı iz süren stop'la taşınır: büyük hareket (%20-30)
   yakalanabilir; stop fiyatın arkasından gelir. İşe yarayıp yaramadığına geçmiş veride kendisi karar verir.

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
        YARDIM.format(p1=pump.PUMP_1M, p5=pump.PUMP_5M, p15=pump.PUMP_15M, saniye=config.TRACK_SECONDS, kaynak=len(config.NEWS_FEEDS), haber_dk=config.NEWS_MINUTES, otomatik=", ".join(f"{m} her {h:g} saatte" for m, h in AUTO_SCANS.items()) or "kapalı",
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
        position = note.startswith("Kullanıcının")
        if sym in seen or not claude_ok() or (not position and (_budget_left(kb) <= 0 or guard.brake(kb))):
            continue  # açık pozisyonu ilgilendiren haber her zaman incelenir (nadir ve önemli)
        if await analyze_candidates(bot, mode, sym_list=[sym], tetik="haber", not_=note):
            seen.add(sym)
    # Claude'un incelemediği haberler: ücretsiz "haber + teknik teyit" takibi
    for it in items:
        mood, macro = news.sentiment(it["baslik"])
        if not mood:
            continue  # yönü belirsiz haber: tahmin yürütme
        syms = [f"{b}/USDT" for b in sorted(news.coins_in(it["baslik"], bases))]
        if not syms and macro:
            syms = ["BTC/USDT"]  # makro haber (Fed, enflasyon...): piyasanın tamamını etkiler
        yon = "short" if mood == "kotu" else "long"
        for sym in syms[:2]:
            if sym in seen or sym in open_by_sym:
                continue
            if yon == "short" and not await asyncio.to_thread(market_data.futures_symbol, sym):
                continue
            added = await asyncio.to_thread(lambda s=sym, y=yon, b=it["baslik"]: watch.add_news(_kb(), s, y, b))
            dip = mood == "kotu" and await asyncio.to_thread(
                lambda s=sym, b=it["baslik"]: watch.add_dip(_kb(), s, pump.last_prices.get(s), b))
            if added or dip:
                seen.add(sym)
                word = "kötü" if mood == "kotu" else "iyi"
                plan = (f"grafik de {'düşüşü' if yon == 'short' else 'yükselişi'} teyit ederse {yon.upper()} "
                        "planı vereceğim (2 saat)")
                if dip:
                    plan += ("; fiyat aşırı düşer ve satış baskısı biterse dipten LONG planı da "
                             "vereceğim (6 saat)")
                await broadcast(bot, f"👀 {sym} için {word} haber: {agent._short(it['baslik'], 100)}\n"
                                     f"Haberin etkisi bir olasılık: {plan}.")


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


PUMP_SECONDS = int(os.getenv("ANALIST_PUMP_SANIYE", "20"))  # 20 sn: pump'ı erken yakala (tek istek, ücretsiz)


async def watch_events(bot) -> None:
    """Teyit bekleyen fırsatlar: geri çekilme bölgesine gelindi mi, haber grafikte teyit edildi mi?"""
    try:
        evs = await asyncio.to_thread(lambda: watch.check(_kb(), dict(pump.last_prices)))
    except Exception:
        log.exception("izleme hatası")
        return
    for e in evs:
        w, sig = e["w"], e["sig"]
        side = "LONG" if w["yon"] == "long" else "SHORT"
        if e["tur"] == "cekilme":
            if sig:
                await broadcast(bot, f"🎯 {w['sembol']} beklediğim geri çekilme geldi ({tracker.fmt(e['fiyat'])}) "
                                     f"ve grafik teyit etti → {side} planı (ücretsiz kural planı):")
            else:
                await broadcast(bot, f"👀 {w['sembol']} geri çekilme bölgesine geldi ama teyit yok: {e['neden']}. "
                                     "Vazgeçtim, girme.")
                continue
        elif e["tur"] == "dip":
            await broadcast(bot, f"🛒 DİPTEN ALIM — {w['sembol']} kötü haberden sonra %{abs(e['dusus']):g} düştü ve "
                                 "satış baskısı bitti gibi (RSI dipten dönüyor, MACD yukarı, son mum yeşil) → LONG planı:\n"
                                 f"Haber: {agent._short(w['neden'], 120)}")
        elif e["tur"] == "listeleme":
            await broadcast(bot, f"📢➕📊 {w['sembol']} listeleme duyurusundan sonra fiyat yükseliyor ve grafik teyit etti "
                                 f"→ LONG planı:\nDuyuru: {agent._short(w['neden'], 120)}")
        else:
            await broadcast(bot, f"📰➕📊 {w['sembol']} haberi grafikte de teyit edildi → {side} planı:\n"
                                 f"Haber: {agent._short(w['neden'], 120)}")
        await broadcast(bot, agent.signal_text(sig), entry_buttons(sig["id"]))


LISTING_SECONDS = int(os.getenv("ANALIST_LISTELEME_SANIYE", "60"))


async def listing_job(context: ContextTypes.DEFAULT_TYPE):
    """Dakikada bir: Binance'in yeni listeleme duyurusu var mı? (ücretsiz)"""
    try:
        fresh = await asyncio.to_thread(lambda: listing.new_announcements(_kb()))
    except Exception as exc:
        log.warning("listeleme duyurusu okunamadı: %s", exc)
        return
    for a in fresh:
        lines = [f"📢 BINANCE LİSTELEME: {a['baslik']}"]
        for c in a["coinler"][:3]:
            sym = f"{c}/USDT"
            def prep(sym=sym):
                k = _kb()
                on_spot = sym in pump.last_prices
                if on_spot and backtest.strategy_ok(k, "listeleme"):
                    watch.add_listing(k, sym, a["baslik"])
                return on_spot
            try:
                on_spot = await asyncio.to_thread(prep)
            except Exception:
                log.exception("listeleme izleme hatası")
                continue
            if not on_spot:
                lines.append(f"• {c}: Binance'te henüz işlem görmüyor. Açılış anı aşırı oynak olur, kovalamayın.")
            elif backtest.strategy_ok(_kb(), "listeleme"):
                lines.append(f"• {c}: Binance'te zaten var. 2 saat izliyorum: fiyat yükselir ve grafik teyit ederse "
                             "LONG planı vereceğim. Şimdi koşarak girmeyin.")
            else:
                lines.append(f"• {c}: geçmiş duyurularda bu strateji zarar ettirdi, plan vermeyeceğim.")
        await broadcast(context.bot, "\n".join(lines))


async def pump_job(context: ContextTypes.DEFAULT_TYPE):
    """Dakikada bir: sert yükselen/düşen coinleri yakala, hemen bildir, incele; izleme listesini kontrol et."""
    try:
        hits = await asyncio.to_thread(pump.poll)
    except Exception:
        log.exception("pump tarama hatası")
        return
    await watch_events(context.bot)
    if not hits:
        return
    kb = _kb()
    open_syms = {s["sembol"] for s in kb.open_signals()}
    for h in hits[:3]:
        icon = "🚀 PUMP" if h["tur"] == "pump" else "💥 DUMP"
        if h["sembol"] in open_syms:
            continue
        ch = lambda v: "—" if v is None else f"{v:+.1f}%"  # noqa: E731
        head = (f"{icon} {h['sembol']}: 1 dk {ch(h.get('degisim_1dk'))} · 5 dk {ch(h['degisim_5dk'])} "
                f"· 15 dk {ch(h['degisim_15dk'])} "
                f"· fiyat {tracker.fmt(h['fiyat'])}\n")
        brk = guard.brake(kb)
        if brk:
            await broadcast(context.bot, head + "🧯 Kayıp freni açık, mola veriyorum: bu harekete plan vermiyorum.")
            continue
        can_analyze = claude_ok() and _budget_left(kb) > 0 and kb.analyses_since(_since(2), h["sembol"]) == 0
        if can_analyze:
            await broadcast(context.bot, head + "🔎 İnceliyorum: kâr fırsatı var mı, long mu short mu…")
            btc = await asyncio.to_thread(guard.btc_change_1h)
            note = (f"Hareket: {json.dumps(h, ensure_ascii=False)}. Fiyat 1 dakikada %{h.get('degisim_1dk')}, "
                    f"5 dakikada %{h['degisim_5dk']}, 15 dakikada %{h['degisim_15dk']} değişti. BTC son 1 saat: %{btc}.")
            if await analyze_candidates(context.bot, "pump", sym_list=[h["sembol"]], tetik="pump", not_=note):
                return  # dakikada en fazla bir inceleme
            # Claude çalışamadı (kredi vb.): aşağıda ücretsiz kural planına düş
        want = "long" if h["tur"] == "pump" else "short"

        def rule():
            k = _kb()
            block = guard.check(k, h["sembol"], want)
            if block:
                return ("guard", block, None)
            if not backtest.strategy_ok(k, h["tur"]):
                w = watch.add_pullback(k, h)
                return ("yok", f"geçmiş veride {backtest.STRATEGY_NAME[h['tur']]} zarar ettirdi", None, w)
            cands = scanner.scan("kisa", symbols=[h["sembol"]], top=2, min_score=-99, directions=(want,))
            c = cands[0] if cands else None
            if not c:
                return ("yok", "veri alınamadı", None)
            h["fonlama"] = market_data.funding_pct(h["sembol"])
            h["fonlama_max"] = pump.FUNDING_MAX if backtest.funding_ok(k) else 999
            stats = k.setup_stats(pump.setup_key(h, c))
            ok, _, lesson = pump.judge(stats)
            if not ok:
                return ("ogrendi", lesson, c)
            why: list[str] = []
            plan = pump.plan_from(h, c, bool(market_data.futures_symbol(h["sembol"])), stats,
                                  rule_params.load(k), why)
            if not plan:
                w = watch.add_pullback(k, h)
                return ("yok", why[0] if why else "kurallarıma uymadı", c, w)
            plan["bitis"] = (datetime.now(timezone.utc) + timedelta(hours=plan.pop("_sure_saat"))).isoformat(timespec="seconds")
            return ("plan", k.signal(k.add_signal(**plan)), c)
        try:
            res = await asyncio.to_thread(rule)
        except Exception:
            log.exception("kural planı hatası")
            res = ("yok", "hata", None)
        kind, val, c = res[0], res[1], res[2]
        side = want.upper()
        if kind == "plan":
            await broadcast(context.bot, head + "Kurallarımla plan çıkardım (Claude incelemedi, düşük güven, en fazla 2x):")
            await broadcast(context.bot, agent.signal_text(val), entry_buttons(val["id"]))
            open_syms.add(h["sembol"])
            continue
        if kind == "guard":
            await broadcast(context.bot, head + f"🤚 {side} yok: {val}.")
            continue
        if kind == "ogrendi":
            await broadcast(context.bot, head + f"🧠 Öğrendim: {val}. Kovalamayın.")
            continue
        seen = ""
        if c:
            good = [n for n in c["nedenler"] if "düşüşte" not in n and "yükselişte" not in n][:2]
            seen = (f"\n📊 5 dk ve 1 saatlik grafiğe baktım · 1 saatlik: {c.get('ust_trend') or '?'}"
                    + (f" · {', '.join(good)}" if good else ""))
        w = res[3] if len(res) > 3 else None
        follow = (f"\n👀 Takipteyim: fiyat {watch.zone_text(w)} bölgesine geri {'çekilirse' if side == 'LONG' else 'tepki verirse'} "
                  f"ve grafik teyit ederse {side} planı vereceğim (3 saat)." if w else "")
        await broadcast(context.bot, head + f"🤚 Şimdi {side} yok: {val}.{seen}{follow}\n"
                        f"Yani: şimdi girme, {'zirveyi' if side == 'LONG' else 'dibi'} kovalamak riskli.")


RULE_PLANS_PER_DAY = int(os.getenv("ANALIST_KURAL_PLAN_GUN", "6"))
RULE_PLANS_LIMIT = {"kisa": RULE_PLANS_PER_DAY, "orta": 3, "uzun": 2}  # vadeye göre günlük ücretsiz plan sınırı
RULE_TUR = {"kisa": "anlik", "orta": "orta", "uzun": "uzun"}


async def rule_plans(bot, cands: list[dict], mode: str = "kisa") -> None:
    """Claude'suz planlar (vadeye göre günlük sınırla). Geçmiş veride bu vade zarar ettiriyorsa plan yok."""
    def work():
        kb = _kb()
        tur = RULE_TUR[mode]
        if not backtest.strategy_ok(kb, tur):
            return []  # geçmiş veride komisyon sonrası kanıtlanmış zarar
        made = kb.db.execute("SELECT COUNT(*) FROM sinyaller WHERE kurulum LIKE ? AND olusturma >= ?",
                             (f"kural|{tur}|%", _since(24))).fetchone()[0]
        params = rule_params.load(kb, mode)
        open_syms = {s["sembol"] for s in kb.open_signals()}
        out = []
        for c in cands:
            if made >= RULE_PLANS_LIMIT[mode]:
                break
            if c["puan"] < params["giris_puani"]:
                continue  # seçicilik: geçmiş veride öğrenilen en düşük puan
            if c["sembol"] in open_syms or guard.check(kb, c["sembol"], c["yon"], mode=mode):
                continue
            hit = {"sembol": c["sembol"], "tur": tur, "fiyat": c["ana"]["fiyat"]}
            stats = kb.setup_stats(pump.setup_key(hit, c))
            plan = pump.plan_from(hit, c, bool(market_data.futures_symbol(c["sembol"])), stats, params,
                                  tf=rule_params.TIMEFRAME[mode])
            if not plan:
                continue
            plan["bitis"] = (datetime.now(timezone.utc) + timedelta(hours=plan.pop("_sure_saat"))).isoformat(timespec="seconds")
            out.append(kb.signal(kb.add_signal(**plan)))
            open_syms.add(c["sembol"])
            made += 1
        return out
    try:
        sigs = await asyncio.to_thread(work)
    except Exception:
        log.exception("kural planı hatası")
        return
    head = {"kisa": "⚡ KISA VADE FIRSAT", "orta": "📊 ORTA VADE FIRSAT (1-5 gün)",
            "uzun": "🗓 UZUN VADE FIRSAT (1-4 hafta)"}[mode]
    for sig in sigs:
        await broadcast(bot, f"{head} — ücretsiz kural planı (Claude incelemedi)")
        await broadcast(bot, agent.signal_text(sig), entry_buttons(sig["id"]))


async def trend_job(context: ContextTypes.DEFAULT_TYPE):
    """4 saatte bir (mum kapanınca): büyük coinlerde yeni kırılım → trend takibi planı (ücretsiz)."""
    try:
        hits = await asyncio.to_thread(trend.scan)
    except Exception:
        log.exception("trend taraması hatası")
        return

    def make(h):
        k = _kb()
        if any(s["sembol"] == h["sembol"] for s in k.open_signals()):
            return None, "o coinde zaten açık işlem var"
        if not backtest.strategy_ok(k, "trend"):
            return None, "geçmiş veride trend takibi zarar ettirdi"
        block = guard.check(k, h["sembol"], h["yon"], mode="uzun")   # yalnız kayıp freni
        if block:
            return None, block
        p = trend.plan(h["sembol"], h["yon"], h["fiyat"], h["atr"], datetime.now(timezone.utc))
        return k.signal(k.add_signal(**p)), ""
    for h in hits[:3]:
        try:
            sig, _ = await asyncio.to_thread(make, h)
        except Exception:
            log.exception("trend planı hatası")
            continue
        if sig:
            await broadcast(context.bot, f"📈 TREND TAKİBİ: {h['sembol']} 4 saatlik grafikte yeni "
                                         f"{'yükseliş' if h['yon'] == 'long' else 'düşüş'} kırılımı (ücretsiz kural planı):")
            await broadcast(context.bot, agent.signal_text(sig), entry_buttons(sig["id"]))


async def funding_job(context: ContextTypes.DEFAULT_TYPE):
    """Saatte bir: sanal funding arbitrajı cüzdanını güncelle; yalnız açılış/kapanışta kısa mesaj."""
    try:
        msgs = await asyncio.to_thread(lambda: funding.run(_kb()))
    except Exception:
        log.exception("funding cüzdanı hatası")
        return
    for m in msgs:
        await broadcast(context.bot, m)


async def slow_rule_job(context: ContextTypes.DEFAULT_TYPE):
    """Uzun vade (günlük grafik) ücretsiz tarama: 6 saatte bir."""
    try:
        cands = await asyncio.to_thread(lambda: scanner.scan("uzun", top=6, min_score=INSTANT_THRESHOLD))
        await rule_plans(context.bot, cands, "uzun")
    except Exception:
        log.exception("uzun vade kural taraması hatası")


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
                if await asyncio.to_thread(lambda c=c, m=mode: guard.check(_kb(), c["sembol"], c["yon"], mode=m)):
                    continue  # kayıp freni, BTC ters gidiyor ya da kötü saat
                seen.add(c["sembol"])
                fresh.append(c)
            budget = max(0, _budget_left(kb)) if claude_ok() else 0
            if fresh and budget:
                log.info("anlık adaylar: %s", [(c["sembol"], c["yon"], c["puan"]) for c in fresh[:2]])
                if await analyze_candidates(context.bot, mode, cands=fresh[:min(2, budget)], tetik="anlik"):
                    continue
            if fresh and mode in ("kisa", "orta"):  # Claude yok/hak bitti: ücretsiz kural planı
                await rule_plans(context.bot, fresh[:2], mode)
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
    try:  # açık sinyalleri A/B cüzdanlarına ekle (eklenmişse bir şey yapmaz)
        await asyncio.to_thread(lambda: tracker.backfill_shadows(_kb()))
    except Exception:
        log.exception("A/B cüzdan ekleme hatası")
    mine = portfolio.simulate(portfolio.closed_rows(kb, only_user=True), start)
    allb = portfolio.simulate(portfolio.closed_rows(kb, only_user=False), start)
    r = portfolio.ab(kb)

    def line(title: str, x: dict, acik: int | None = None) -> str:
        icon = "⚪" if not x["islem"] else "🟢" if x["kar"] >= 0 else "🔴"
        tail = f" · {acik} açık" if acik else ""
        return (f"{icon} {title}: {x['baslangic']:.0f}$ → {x['kasa']:.2f}$ ({x['kar_%']:+.1f}%) · "
                f"{x['islem']} işlem, {x['kazanan']} kazanç{tail}")

    lines = ["💼 SANAL KASA (gerçek para yok)",
             line("Senin işlemlerin", mine),
             line("Botun tüm sinyalleri", allb),
             "",
             f"🆚 Yarış (ikisi de {portfolio.AB_START:.0f}$, aynı sinyaller, işleme kasanın yarısı):",
             line("🅰️ Botun hedefi", r["a"], r["a_acik"]),
             line("🅱️ %1 stop / %3 hedef", r["b"], r["b_acik"])]
    if r["a"]["islem"] and r["b"]["islem"]:
        diff = r["b"]["kasa"] - r["a"]["kasa"]
        lines.append(f"→ {'🅱️' if diff > 0 else '🅰️'} önde: {abs(diff):.2f}$")
    open_mine = [s for s in kb.open_signals() if s.get("kullanici") == "girdi"]
    lines += ["", funding.line(kb)]
    if open_mine:
        bal = mine["kasa"]
        parts = []
        for s in open_mine:
            try:
                price = await asyncio.to_thread(market_data.last_price, s["sembol"])
            except Exception:
                price = None
            now = portfolio.open_pnl(s, bal, price)["simdi"]
            parts.append(f"{s['sembol'].split('/')[0]} {now:+.2f}$" if now is not None else s["sembol"].split("/")[0])
        lines += ["", "⏳ Açık: " + " · ".join(parts)]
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
    lines.append("\nÜcretsiz planlarda şu an kullandığım ayarlar (kendim öğreniyorum):")
    for m in rule_params.MODES:
        ok = "" if backtest.strategy_ok(kb, RULE_TUR[m]) else " ⛔ geçmiş veride zarar ettirdi, durdurdum"
        lines.append(f"• {rule_params.MODE_NAME[m]}{ok}: {rule_params.describe(rule_params.load(kb, m))}")
    last = kb.db.execute("SELECT icerik, olusturma FROM notlar WHERE tur='ayar_degisikligi' ORDER BY id DESC LIMIT 1").fetchone()
    if last:
        lines.append(f"Son değişiklik ({agent._tr_time(last[1])}): {agent._short(last[0], 300)}")
    setups = [x for x in kb.setup_stats() if x["n"]][:6]
    if setups:
        from . import stats as st
        lines.append("\nKurulum türlerine göre canlı sonuçlar:")
        for x in setups:
            live, bt = kb.setup_rs(x["kurulum"])
            v, s = st.verdict(live + bt, pump.MIN_SAMPLES)
            mark = {"iyi": "✅", "kotu": "❌", "belirsiz": "➖", "az_veri": "…"}[v]
            lines.append(f"{mark} {report._setup_name(x['kurulum'])}: {x['n']} canlı deneme, {x['ort_r']:+}R"
                         + (f" · geçmiş veride {len(bt)} işlem" if bt else ""))
        lines.append(f"(Bir türü ancak en az {pump.MIN_SAMPLES} denemede ve şans payı dışında zarar ettirdiyse bırakırım.)")
    hours = guard.blocked_hours(kb)
    lines.append("🕐 Saat kısıtı: " + (", ".join(backtest.block_name(b) for b in hours) if hours
                                       else "yok (saatler arasında anlamlı fark görmedim)"))
    lines.append(f"💸 Fonlama filtresi: " + (f"açık (fonlama %{pump.FUNDING_MAX:g}+ olan kalabalık tarafa girmem)"
                                           if backtest.funding_ok(kb) else "kapalı (geçmiş veride işe yaramadı)"))
    brk = guard.brake(kb)
    if brk:
        lines.append(f"🧯 Kayıp freni AÇIK: {(brk['bitis'] + timedelta(hours=3)).strftime('%H:%M')}'e kadar mola")
    bt_sum = kb.setting(backtest.SUMMARY_KEY)
    if bt_sum:
        lines.append("📼 Geçmiş veride deneme yapıyorum (sessizce, her gün) · ayrıntı: /gecmis")
    rp = kb.setting(replay.SUMMARY_KEY)
    if rp:
        lines.append(rp)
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
        text = ("💰 Tasarruf modu AÇIK: otomatik işlerin hepsi ücretsiz kurallarla yapılır.\n"
                "• Fırsatlar (kısa/orta/uzun vade), pump avı, geri çekilme, haber + teyit, dipten alım: ücretsiz kurallar\n"
                "• Geçmiş veride deneme ve ayar öğrenmesi: ücretsiz\n"
                "• Haberler: yorumsuz kısa başlık (ücretsiz)\n"
                "• Claude yalnız: senin komutların (/analiz, /firsat, /haberler), açık pozisyonunla ilgili haber, "
                "haftada bir ayar değerlendirmesi ve yeni kitap okuma (ucuz model)\n"
                "• Fiyat takibi, GİR / SAT / STOP mesajları: aynen çalışır (ücretsiz)\n"
                f"(Son 24 saatte otomatik Claude incelemesi: {used})\n"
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
    ("karne", "Haftalık karne: bu hafta ne oldu"),
    ("gecmis", "Geçmiş veride deneme sonuçları"),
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


async def ab_backfill_job(context: ContextTypes.DEFAULT_TYPE):
    """Açılışta: ikizi olmayan açık sinyalleri A/B cüzdanlarına ekle (sessiz)."""
    try:
        n = await asyncio.to_thread(lambda: tracker.backfill_shadows(_kb()))
        if n:
            log.info("A/B cüzdanlarına %s açık sinyal eklendi", n)
    except Exception:
        log.exception("A/B cüzdan ekleme hatası")


async def track_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        msgs = await asyncio.to_thread(lambda: tracker.check(_kb()))
    except Exception:
        log.exception("takip hatası")
        return
    for m in msgs:
        await broadcast(context.bot, m["text"], m["buttons"])
    if msgs:
        note = await asyncio.to_thread(lambda: guard.brake_news(_kb()))
        if note:
            await broadcast(context.bot, note)
            context.application.create_task(review_backtest(context.bot, force=True))  # sessiz: yalnız değişiklik


_bt_lock = asyncio.Lock()


async def review_backtest(bot, force: bool = False, chat_ids=None) -> str | None:
    """Geçmiş veride deneme (ücretsiz, birkaç dakika sürebilir). Sessiz öğrenir: kendiliğinden çalıştığında
    yalnız önemli bir şey değiştirdiyse kısaca yazar; istenirse (chat_ids) tam özeti gönderir."""
    if _bt_lock.locked():
        return None
    async with _bt_lock:
        try:
            res = await asyncio.to_thread(lambda: backtest.learn(_kb(), force=force))
        except Exception:
            log.exception("geçmiş veri denemesi hatası")
            return None
    if not res:
        return None
    text, changes = res
    if chat_ids:
        await broadcast(bot, text, chat_ids=chat_ids)
    elif changes:
        await broadcast(bot, "🧠 Geçmiş veriden kendi kendime öğrendim:\n" + "\n".join(changes[:6])
                        + "\nAyrıntı: /gecmis")
    return text


async def learn_job(context: ContextTypes.DEFAULT_TYPE):
    # 1) Ücretsiz: stop olan işlemlerden sonra fiyat ne yaptı? Gerekirse stop ayarını kendisi değiştirir.
    def free():
        kb = _kb()
        rule_params.review_stops(kb)
        return rule_params.self_tune(kb), replay.run(kb)
    try:
        note, lessons = await asyncio.to_thread(free)
        if note:
            await broadcast(context.bot, f"🧠 Tecrübeden öğrendim: {note}")
        if lessons:  # sessiz: yalnız yeni, şans dışı bir ders çıktıysa
            await broadcast(context.bot, "\n".join(lessons))
    except Exception:
        log.exception("ücretsiz öğrenme hatası")
    await review_backtest(context.bot)  # günde bir: geçmiş veride deneme + olasılıkla ayar/saat/BTC öğrenmesi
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


async def weekly_job(context: ContextTypes.DEFAULT_TYPE):
    try:
        text = await asyncio.to_thread(lambda: report.weekly(_kb()))
    except Exception:
        log.exception("haftalık karne hatası")
        return
    await broadcast(context.bot, text)


@guarded
async def karne(update: Update, context: ContextTypes.DEFAULT_TYPE):
    days = int(context.args[0]) if context.args and context.args[0].isdigit() else 7
    await update.message.reply_text(await asyncio.to_thread(lambda: report.weekly(_kb(), days)))


@guarded
async def gecmis(update: Update, context: ContextTypes.DEFAULT_TYPE):
    kb = _kb()
    if context.args and context.args[0].lower() in ("yenile", "simdi", "şimdi"):
        if _bt_lock.locked():
            return await update.message.reply_text("Zaten çalışıyor, birkaç dakika sonra sonucu yazacağım.")
        await update.message.reply_text("📼 Geçmiş veride deniyorum (ücretsiz, 2-5 dakika sürebilir)…")
        if not await review_backtest(context.bot, force=True, chat_ids=[update.effective_chat.id]):
            await update.message.reply_text("Deneme yapılamadı (veri alınamadı). Biraz sonra tekrar dene.")
        return
    text = kb.setting(backtest.SUMMARY_KEY)
    when = kb.setting_time(backtest.RUN_KEY)
    if not text:
        return await update.message.reply_text("Henüz geçmiş veride deneme yapmadım. Hemen denemek için: /gecmis yenile")
    rows = kb.backtest_rows()
    lines = [text, ""]
    groups: dict[str, list[float]] = {}
    for r in rows:
        groups.setdefault(report._setup_name(r["kurulum"]), []).append(r["r"])
    from . import stats as st
    for name, rs in sorted(groups.items(), key=lambda kv: -len(kv[1]))[:6]:
        v, s = st.verdict(rs, pump.MIN_SAMPLES)
        mark = {"iyi": "✅", "kotu": "❌", "belirsiz": "➖", "az_veri": "…"}[v]
        lines.append(f"{mark} {name}: {st.describe(s)}")
    lines.append(f"\n(Son deneme: {agent._tr_time(when)} · ✅ kanıtlanmış artı · ❌ kanıtlanmış eksi · ➖ belirsiz/şans · "
                 "… az veri)\nYenilemek için: /gecmis yenile")
    await update.message.reply_text("\n".join(lines))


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
    app.add_handler(CommandHandler("karne", karne, block=False))
    app.add_handler(CommandHandler("gecmis", gecmis, block=False))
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
        jq.run_once(ab_backfill_job, when=5, name="ab-cuzdan")  # açık sinyalleri A/B cüzdanlarına ekle (bir kez)
        if PUMP_SECONDS > 0:
            jq.run_repeating(pump_job, interval=PUMP_SECONDS, first=60, name="pump")
        jq.run_repeating(news_job, interval=config.NEWS_MINUTES * 60, first=30)  # haber + son dakika
        if LISTING_SECONDS > 0:
            jq.run_repeating(listing_job, interval=LISTING_SECONDS, first=45, name="listeleme")
        jq.run_repeating(learn_job, interval=3 * 3600, first=300)   # kitap + öğrenme
        # Pazar 20:00 (Türkiye) = 17:00 UTC; PTB'de 0 = pazar
        jq.run_repeating(slow_rule_job, interval=6 * 3600, first=900, name="uzun-kural")
        _n = datetime.now(timezone.utc)
        _next4 = (_n.replace(minute=0, second=0, microsecond=0) + timedelta(hours=4 - _n.hour % 4)
                  + timedelta(minutes=3))   # 4 saatlik mum kapandıktan 3 dk sonra
        jq.run_repeating(trend_job, interval=4 * 3600, first=(_next4 - _n).total_seconds(), name="trend")
        jq.run_repeating(funding_job, interval=3600, first=240, name="fonlama")
        jq.run_daily(weekly_job, time=dtime(17, 0, tzinfo=timezone.utc), days=(0,), name="karne")
        if INSTANT_MINUTES > 0 and INSTANT_MODES:
            jq.run_repeating(instant_job, interval=INSTANT_MINUTES * 60, first=180, name="anlik")
        for i, (mode, hours) in enumerate(AUTO_SCANS.items()):
            jq.run_repeating(scan_job, interval=hours * 3600, first=600 + 300 * i, data=mode, name=f"tarama-{mode}")
    log.info("Bot çalışıyor.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
