"""Telegram botu: ajanı telefondan yönetmek için.

Ortam değişkenleri:
    TELEGRAM_BOT_TOKEN          @BotFather'ın verdiği anahtar (zorunlu)
    TELEGRAM_IZINLI_KULLANICI   Botu kullanabilecek Telegram kullanıcı kimliği/kimlikleri (virgülle)
                                Boşsa bot yalnızca /start'a cevap verip kimliğinizi söyler.
    ANALIST_OTOMATIK_SAAT       Otomatik döngü aralığı, saat (varsayılan 4; 0 = kapalı)

Çalıştırma:  python -m analist.telegram_bot
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from . import agent, config, learning, library, news
from .knowledge import KnowledgeBase

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger("analist.bot")

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
ALLOWED = {int(x) for x in os.environ.get("TELEGRAM_IZINLI_KULLANICI", "").replace(" ", "").split(",") if x}
AUTO_HOURS = float(os.getenv("ANALIST_OTOMATIK_SAAT", "4"))
MAX_MSG = 3800  # Telegram sınırı 4096

YARDIM = """Kripto Analist AI 🤖

/analiz BTC — tam analiz + rapor (birkaç dakika sürer)
/analiz ETH FOMC'ye odaklan — ek talimatla analiz
/haberler — son haber başlıkları
/haberler ETF — anahtar kelimeyle filtre
/ogren — süresi dolan tahminleri puanla, kurallarını güncelle
/kurallar — ajanın güncel çalışma kitabı (playbook)
/istatistik — tahmin isabet oranı
/kimlik — Telegram kullanıcı kimliğiniz

📚 Bir PDF/TXT kitap gönderin: okuyup ders çıkarır.
⏰ Her {saat} saatte bir izleme listesini ({liste}) kendiliğinden analiz eder.

Yatırım tavsiyesi değildir."""


def _kb() -> KnowledgeBase:
    # SQLite bağlantısı iş parçacıkları arasında paylaşılamaz; her işte yenisi açılır.
    return KnowledgeBase()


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
            log.exception("komut hatası")
            await update.message.reply_text(f"⚠️ Hata: {exc}")
    return wrapper


async def send_report(bot, chat_id: int, path: str, title: str) -> None:
    text = Path(path).read_text(encoding="utf-8")
    summary = text if len(text) <= MAX_MSG else text[:MAX_MSG] + "\n\n… (tamamı ekteki dosyada)"
    await bot.send_message(chat_id=chat_id, text=f"📊 {title}\n\n{summary}")
    with open(path, "rb") as f:
        await bot.send_document(chat_id=chat_id, document=f, filename=Path(path).name)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not _authorized(update):
        return await _deny(update)
    await update.message.reply_text(
        YARDIM.format(saat=AUTO_HOURS or "—", liste=", ".join(config.WATCHLIST))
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
        return kb.recent_news(limit=15, keyword=" ".join(context.args) or None)
    rows = await asyncio.to_thread(work)
    if not rows:
        return await update.message.reply_text("Haber bulunamadı.")
    lines = [f"• [{r['kaynak']}] {r['baslik']}\n  {r['url']}" for r in rows]
    await update.message.reply_text("\n".join(lines)[:MAX_MSG], disable_web_page_preview=True)


@guarded
async def ogren(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🧠 Tahminler puanlanıyor…")
    def work():
        kb = _kb()
        n = learning.evaluate_due(kb)
        changed = learning.update_playbook(kb) if n else False
        return n, changed, kb.stats()
    n, changed, stats = await asyncio.to_thread(work)
    msg = f"{n} tahmin değerlendirildi." + (" Kurallar güncellendi, /kurallar ile bakın." if changed else "")
    await update.message.reply_text(f"{msg}\nİstatistik: {stats}")


@guarded
async def kurallar(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text((_kb().playbook() or "Boş")[:MAX_MSG])


@guarded
async def istatistik(update: Update, context: ContextTypes.DEFAULT_TYPE):
    s = _kb().stats()
    if not s.get("degerlendirilen"):
        return await update.message.reply_text("Henüz puanlanmış tahmin yok. Tahminlerin süresi doldukça dolacak.")
    await update.message.reply_text(
        f"Puanlanan tahmin: {s['degerlendirilen']}\n"
        f"Yön isabeti: %{s['yon_isabeti_%']}\n"
        f"Önce hedefe ulaşan: %{s['hedef_once_%']} · önce stop olan: %{s['stop_once_%']}\n"
        f"Brier skoru: {s['brier_skoru']} (0 mükemmel, 0.25 yazı-tura)"
    )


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


async def auto_cycle(context: ContextTypes.DEFAULT_TYPE):
    """Zamanlanmış döngü: haber → kitap → öğren → izleme listesi analizi → raporları gönder."""
    def prep():
        kb = _kb()
        news.collect(kb)
        library.read_library(kb)
        if learning.evaluate_due(kb):
            learning.update_playbook(kb)
    try:
        await asyncio.to_thread(prep)
    except Exception:
        log.exception("otomatik döngü hazırlık hatası")
    for sym in config.WATCHLIST:
        try:
            path = await asyncio.to_thread(lambda s=sym: agent.analyze(s, _kb()))
            for chat_id in ALLOWED:
                await send_report(context.bot, chat_id, path, f"⏰ Otomatik {sym} analizi")
        except Exception as exc:
            log.exception("otomatik analiz hatası")
            for chat_id in ALLOWED:
                await context.bot.send_message(chat_id=chat_id, text=f"⚠️ {sym} otomatik analizi başarısız: {exc}")


def main() -> None:
    if not TOKEN:
        raise SystemExit("TELEGRAM_BOT_TOKEN ayarlı değil.")
    if not ALLOWED:
        log.warning("TELEGRAM_IZINLI_KULLANICI boş: bot yalnızca kimlik bildirecek.")
    app = Application.builder().token(TOKEN).build()
    app.add_handler(CommandHandler(["start", "yardim", "help"], start))
    app.add_handler(CommandHandler("kimlik", kimlik))
    app.add_handler(CommandHandler("analiz", analiz, block=False))
    app.add_handler(CommandHandler("haberler", haberler, block=False))
    app.add_handler(CommandHandler("ogren", ogren, block=False))
    app.add_handler(CommandHandler(["kurallar", "playbook"], kurallar))
    app.add_handler(CommandHandler("istatistik", istatistik))
    app.add_handler(MessageHandler(filters.Document.ALL, kitap, block=False))
    if AUTO_HOURS > 0 and ALLOWED:
        app.job_queue.run_repeating(auto_cycle, interval=AUTO_HOURS * 3600, first=120)
    log.info("Bot çalışıyor.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
