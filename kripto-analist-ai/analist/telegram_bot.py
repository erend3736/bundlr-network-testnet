"""Telegram botu: ajanı telefondan yönetmek için.

Ortam değişkenleri:
    TELEGRAM_BOT_TOKEN          @BotFather'ın verdiği anahtar (zorunlu)
    TELEGRAM_IZINLI_KULLANICI   Botu kullanabilecek Telegram kullanıcı kimliği/kimlikleri (virgülle)
                                Boşsa bot yalnızca /start'a cevap verip kimliğinizi söyler.
    ANALIST_OTOMATIK_TARAMA     Otomatik fırsat taraması, "mod:saat" virgülle (varsayılan "orta:4").
                                Örn. "kisa:1,orta:4,uzun:24". Boş = kapalı.

Çalıştırma:  python -m analist.telegram_bot
"""
from __future__ import annotations

import asyncio
import logging
import os
import subprocess
import time
from pathlib import Path

from telegram import Update
from telegram.ext import Application, CommandHandler, ContextTypes, MessageHandler, filters

from . import agent, config, learning, library, market_overview, news, scanner, tracker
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

UPDATE_URL = ("https://raw.githubusercontent.com/erend3736/bundlr-network-testnet/"
              "claude/quirky-planck-4hqcys/kripto-analist-ai/kur.sh")
UPDATE_LOG = "/var/log/kripto-guncelle.log"
UPDATE_MARKER = config.ROOT / "veri" / ".guncelleme_bekliyor"
MAX_MSG = 3800  # Telegram sınırı 4096

YARDIM = """Kripto Analist AI 🤖

/firsat — bütün piyasayı tara, al-sat fırsatı bul (orta vade: 1 sa-4 sa)
/firsat kisa — 1-5-15 dakikalık grafiklerde fırsat
/firsat uzun — günlük grafiklerde fırsat
/sinyaller — takipteki sinyaller ve durumları
/iptal 12 — 12 numaralı sinyalin takibini bırak
/analiz BTC — tek coin için tam analiz + rapor
/analiz ETH FOMC'ye odaklan — ek talimatla analiz
/haberler — son haber başlıkları (global + Türkçe)
/haberler ETF — anahtar kelimeyle filtre
/piyasa — korku/açgözlülük, BTC hakimiyeti, fonlama oranları
/kaynaklar — haber kaynaklarının çalışma durumu
/ogren — kapanan sinyallerden ders çıkar, kurallarını güncelle
/kurallar — ajanın güncel çalışma kitabı (playbook)
/istatistik — sinyal başarı oranı ve kâr/zarar (R)
/guncelle — yeni sürümü indir ve botu yeniden başlat
/surum — çalışan sürüm
/kimlik — Telegram kullanıcı kimliğiniz

📚 Bir PDF/TXT kitap gönderin: okuyup ders çıkarır.
🔔 Sinyalleri Binance'ten {saniye} saniyede bir izler: alım bölgesinde AL, hedefte SAT, stop'ta ZARARI KES mesajı atar.
⏰ Otomatik tarama: {otomatik}
📰 {kaynak} haber kaynağını {haber_dk} dakikada bir tarar; önemli bir gelişme olursa SON DAKİKA bildirimi atar.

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
        YARDIM.format(saniye=config.TRACK_SECONDS, kaynak=len(config.NEWS_FEEDS), haber_dk=config.NEWS_MINUTES, otomatik=", ".join(f"{m} her {h:g} saatte" for m, h in AUTO_SCANS.items()) or "kapalı")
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
    lines = [f"• [{r['kaynak']}] {r['baslik']}\n  {r['url']}" for r in rows]
    await update.message.reply_text("\n".join(lines)[:MAX_MSG], disable_web_page_preview=True)


@guarded
async def ogren(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("🧠 Tahminler puanlanıyor…")
    n = await asyncio.to_thread(lambda: learning.learn_all(_kb()))
    msg = f"{n} kapanan sinyal/tahminden ders çıkarıldı." + (" Kurallar güncellendi, /kurallar ile bakın." if n else "")
    await update.message.reply_text(msg)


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
        await bot.send_message(chat_id=c, text=f"🔍 {scanner.MODES[mode]['ad']} taraması\n\n{report}"[:MAX_MSG])
        for sig in sigs:
            await bot.send_message(chat_id=c, text=agent.signal_text(sig))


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
        state = "⏳ alım bölgesi bekleniyor" if s["durum"] == "bekliyor" else (
            "🟢 pozisyonda" + (" (hedef 1 alındı, stop girişte)" if s["tp1_vuruldu"] else ""))
        lines.append(
            f"#{s['id']} {s['sembol']} ({s['zaman_dilimi']}) — {state}\n"
            f"  alım {tracker.fmt(s['giris_alt'])}-{tracker.fmt(s['giris_ust'])} · stop {tracker.fmt(s['stop_guncel'])}"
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
    for it in news.breaking(new):
        for c in ALLOWED:
            await context.bot.send_message(
                chat_id=c, text=f"🚨 SON DAKİKA [{it['kaynak']}]\n{it['baslik']}\n{it['url']}",
                disable_web_page_preview=True)


def _version() -> str:
    try:
        return subprocess.run(["git", "-C", str(config.ROOT), "log", "-1", "--format=%h · %cd · %s",
                               "--date=format:%d.%m.%Y %H:%M"], capture_output=True, text=True,
                              timeout=10).stdout.strip() or "bilinmiyor"
    except Exception:
        return "bilinmiyor"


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


async def on_startup(app: Application) -> None:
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
        for c in ALLOWED:
            await context.bot.send_message(chat_id=c, text=m)


async def learn_job(context: ContextTypes.DEFAULT_TYPE):
    def work():
        kb = _kb()
        library.read_library(kb)
        return learning.learn_all(kb)
    try:
        n = await asyncio.to_thread(work)
        if n:
            for c in ALLOWED:
                await context.bot.send_message(chat_id=c, text=f"🧠 {n} sonuçtan ders çıkardım ve kurallarımı güncelledim. /kurallar")
    except Exception:
        log.exception("öğrenme hatası")


async def scan_job(context: ContextTypes.DEFAULT_TYPE):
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
    app.add_handler(CommandHandler("guncelleme_log", guncelleme_log))
    app.add_handler(CommandHandler("analiz", analiz, block=False))
    app.add_handler(CommandHandler("firsat", firsat, block=False))
    app.add_handler(CommandHandler("sinyaller", sinyaller))
    app.add_handler(CommandHandler("piyasa", piyasa, block=False))
    app.add_handler(CommandHandler("kaynaklar", kaynaklar, block=False))
    app.add_handler(CommandHandler("iptal", iptal))
    app.add_handler(CommandHandler("haberler", haberler, block=False))
    app.add_handler(CommandHandler("ogren", ogren, block=False))
    app.add_handler(CommandHandler(["kurallar", "playbook"], kurallar))
    app.add_handler(CommandHandler("istatistik", istatistik))
    app.add_handler(MessageHandler(filters.Document.ALL, kitap, block=False))
    if ALLOWED:
        jq = app.job_queue
        jq.run_repeating(track_job, interval=config.TRACK_SECONDS, first=10)  # sinyal takibi
        jq.run_repeating(news_job, interval=config.NEWS_MINUTES * 60, first=30)  # haber + son dakika
        jq.run_repeating(learn_job, interval=3 * 3600, first=300)   # kitap + öğrenme
        for i, (mode, hours) in enumerate(AUTO_SCANS.items()):
            jq.run_repeating(scan_job, interval=hours * 3600, first=600 + 300 * i, data=mode, name=f"tarama-{mode}")
    log.info("Bot çalışıyor.")
    app.run_polling(allowed_updates=Update.ALL_TYPES)


if __name__ == "__main__":
    main()
