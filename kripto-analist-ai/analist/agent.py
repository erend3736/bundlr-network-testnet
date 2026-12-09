"""Analist ajan: Claude, araçlarla teknik + temel analiz yapar ve ölçülebilir tahmin kaydeder."""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone

from anthropic import beta_tool
from pydantic import BaseModel, Field

from . import config, llm, market_data, market_overview, scanner, technical
from .tracker import fmt
from .knowledge import KnowledgeBase, now_iso

SYSTEM = """Sen deneyimli, disiplinli bir kripto piyasası analistisin. Hem teknik hem temel analiz yaparsın,
okuduğun kitaplardan ve kendi geçmiş hatalarından öğrendiklerini uygularsın.

Çalışma ilkelerin:
- Fiyat, indikatör ve seviye rakamlarını yalnızca araçlardan al; asla tahminle rakam yazma.
- Önce büyük zaman dilimi (1d), sonra 4h ve 1h teknik görünümüne bak.
- Önce `piyasa_genel` ile genel havaya (korku/açgözlülük, BTC hakimiyeti, fonlama oranları) bak.
- Temel tarafta son haberleri oku (global kripto, makro/ekonomi ve Türkçe kaynaklar); önemli olanları web araması ile doğrula ve güncel gelişmeleri
  (regülasyon, ETF akışları, makro takvim, borsa/proje olayları, token kilit açılımları) ara.
- `bilgi_ara` ile ilgili kitap derslerini ve benzer durumlardaki geçmiş hatalarını kontrol et;
  bir dersi kullandığında kaynağını (kitap adı) belirt.
- Boğa, ayı ve yatay senaryoları tetikleyici ve geçersizlik seviyeleriyle yaz.
- Tek sembol analizinde sonunda `tahmin_kaydet` aracını tam bir kez çağır (güvenin düşükse yön
  "yatay" ve düşük güven ver; kalibrasyonun puanlanacak). Fırsat taramasında bunun yerine
  `sinyal_ver` kullanılır. Sinyal LONG (yükseliş, spot alım) ya da SHORT (düşüş, vadeli açığa satış)
  olabilir; düşüş trendinde zorla long arama, short değerlendir. Her sinyale kaldıraç öner (1-5x, asla
  5x üstü): güven yüksek ve stop dar ise 3-5x, belirsizlikte 1-2x. Short ve kaldıraç için önce
  `vadeli_durum` ile coinin vadelide olduğunu ve fonlamayı kontrol et; kalabalık tarafa katılma.
- Haberleri ve teknik görünümü birleştir: güçlü bir olumsuz haber long kurulumunu bozar, olumlu haber
  short kurulumunu bozar. Haber ile teknik çelişiyorsa sinyal verme.
- Kısa zaman dilimlerinde (1m, 5m, 15m) gürültü çoktur; her zaman üst zaman dilimiyle teyit et.
- Haberleri aktarma, YORUMLA: kullanıcı haber özeti değil senin kararını ister. Her haber için
  yalnız "fiyata etkisi ne" sorusunu cevapla.
- Raporun EN BAŞINA "## KISA" başlıklı, telefonda okunacak en fazla 7 satırlık bir bölüm yaz
  (tablo, link, uzun cümle yok; her satır tek kısa cümle, emoji ile başla):
  📍 fiyat ve trend · 📰 haberlerin net etkisi (tek cümle) · 🧭 senin kararın (AL / SHORT / BEKLE)
  · 🎯 giriş-stop-hedef seviyeleri (varsa) · ⚠️ en büyük risk · 🔑 kararı değiştirecek seviye.
- Ardından ayrıntılı rapor (Türkçe, Markdown): Teknik Görünüm · Temel/Haber Görünümü ·
  Kitaplardan ve Tecrübeden Dersler · Senaryolar · Tahmin · Riskler. Kaynak bağlantılarını ekle.
- Bu bir yatırım tavsiyesi değildir; raporun sonuna bunu belirten kısa bir not ekle.
"""

SERVER_TOOLS = [
    {"type": "web_search_20260318", "name": "web_search", "max_uses": 8},
    {"type": "web_fetch_20260318", "name": "web_fetch", "max_uses": 5},
]


def build_tools(kb: KnowledgeBase, recorded: list[int]):
    @beta_tool
    def teknik_gorunum(sembol: str, zaman_dilimi: str = "1d") -> str:
        """Bir kripto paritesi için teknik indikatör özetini döndürür (EMA, RSI, MACD, Bollinger, ATR, hacim, destek/direnç, sinyaller).

        Args:
            sembol: Borsa paritesi, örn. BTC/USDT.
            zaman_dilimi: Mum aralığı: 1m, 5m, 15m, 1h, 4h, 1d veya 1w.
        """
        try:
            df = market_data.ohlcv(sembol, zaman_dilimi, limit=300)
            return json.dumps(technical.snapshot(df), ensure_ascii=False)
        except Exception as exc:
            return f"HATA: {exc}"

    @beta_tool
    def son_haberler(anahtar_kelime: str = "", adet: int = 25) -> str:
        """Global kripto, ekonomi/makro (Fed, SEC, piyasalar) ve Türkçe kaynaklardan toplanmış en son haberleri döndürür.

        Args:
            anahtar_kelime: İsteğe bağlı filtre (örn. 'bitcoin', 'ETF', 'SEC'). Boşsa tüm haberler.
            adet: En fazla kaç haber döneceği (1-60).
        """
        rows = kb.recent_news(limit=max(1, min(adet, 60)), keyword=anahtar_kelime or None)
        return json.dumps(rows, ensure_ascii=False) if rows else "Kayıtlı haber yok; web aramasını kullan."

    @beta_tool
    def piyasa_genel() -> str:
        """Piyasanın genel durumu: Korku/Açgözlülük endeksi, toplam piyasa değeri ve 24 saatlik değişim, BTC/ETH hakimiyeti, trend coinler ve BTC/ETH/SOL vadeli fonlama oranları."""
        return json.dumps(market_overview.overview(), ensure_ascii=False)

    @beta_tool
    def bilgi_ara(sorgu: str, tur: str = "") -> str:
        """Bilgi tabanında (okunan kitaplardan çıkarılan dersler, geçmiş tahmin hatalarından dersler, eski raporlar) tam metin arama yapar.

        Args:
            sorgu: Aranacak kavramlar, örn. 'bollinger sıkışma kırılım' veya 'halving sonrası döngü'.
            tur: İsteğe bağlı filtre: kitap_dersi, hata_dersi veya rapor. Boşsa hepsi.
        """
        rows = kb.search(sorgu, tur=tur or None)
        for r in rows:
            r["icerik"] = r["icerik"][:1500]
        return json.dumps(rows, ensure_ascii=False) if rows else "Eşleşen kayıt yok."

    @beta_tool
    def tahmin_kaydet(
        sembol: str, yon: str, hedef: float, gecersizlik: float, sure_saat: int, guven: float, gerekce: str
    ) -> str:
        """Analizin sonucunu ölçülebilir bir tahmin olarak günlüğe kaydeder; süre dolunca otomatik puanlanır.

        Args:
            sembol: Borsa paritesi, örn. BTC/USDT.
            yon: yukari, asagi veya yatay.
            hedef: Beklenen hedef fiyat.
            gecersizlik: Tahmini geçersiz kılacak fiyat (stop seviyesi).
            sure_saat: Tahminin geçerlilik süresi, saat cinsinden (4-720).
            guven: Yönün doğru çıkma olasılığı, 0 ile 1 arasında.
            gerekce: Tahminin kısa gerekçesi (teknik + temel + kullanılan dersler).
        """
        if yon not in {"yukari", "asagi", "yatay"}:
            return "HATA: yon 'yukari', 'asagi' veya 'yatay' olmalı."
        if not 0 <= guven <= 1:
            return "HATA: guven 0 ile 1 arasında olmalı."
        if not 4 <= sure_saat <= 720:
            return "HATA: sure_saat 4 ile 720 arasında olmalı."
        giris = market_data.last_price(sembol)  # giriş fiyatı modelden değil borsadan
        if yon == "yukari" and not (gecersizlik < giris < hedef):
            return f"HATA: yukarı tahminde gecersizlik < giriş ({giris}) < hedef olmalı."
        if yon == "asagi" and not (hedef < giris < gecersizlik):
            return f"HATA: aşağı tahminde hedef < giriş ({giris}) < gecersizlik olmalı."
        bitis = (datetime.now(timezone.utc) + timedelta(hours=sure_saat)).isoformat(timespec="seconds")
        pid = kb.add_prediction(
            sembol=sembol, bitis=bitis, giris_fiyati=giris, yon=yon, hedef=hedef,
            gecersizlik=gecersizlik, guven=guven, gerekce=gerekce,
        )
        recorded.append(pid)
        return f"Kaydedildi: tahmin #{pid}, giriş {giris}, bitiş {bitis}"

    @beta_tool
    def vadeli_durum(sembol: str) -> str:
        """Coinin Binance vadeli piyasa durumu: vadelide var mı (short/kaldıraç mümkün mü), fonlama oranı (hangi taraf kalabalık) ve açık pozisyon büyüklüğü.

        Args:
            sembol: Spot paritesi, örn. SOL/USDT.
        """
        return json.dumps(market_data.futures_info(sembol), ensure_ascii=False)

    return [teknik_gorunum, son_haberler, piyasa_genel, bilgi_ara, vadeli_durum, tahmin_kaydet]


MAX_KALDIRAC = min(5.0, float(os.getenv("ANALIST_MAX_KALDIRAC", "5")))
RISK_PER_TRADE = float(os.getenv("ANALIST_ISLEM_RISKI", "2"))  # kasanın % kaçı tek işlemde riske girer


def safe_leverage(stop_pct: float) -> float:
    """Likidasyon stop'tan en az 3 kat uzakta kalacak en yüksek kaldıraç (1-5x, tam sayı).
    Yaklaşık likidasyon mesafesi %100/kaldıraç; bunun stop mesafesinin 3 katı olması istenir."""
    if stop_pct <= 0:
        return 1.0
    return float(max(1, min(int(MAX_KALDIRAC), int(100 / (3 * stop_pct)))))


MAX_MARGIN_PCT = 30.0  # tek işleme kasanın en fazla %30'u teminat olarak konur


def margin_for(stop_pct: float, lev: float, balance: float = 100.0) -> float:
    """Stop olunursa kasanın en fazla RISK_PER_TRADE %'i kaybedilecek teminat (kasanın %30'unu geçmez)."""
    if stop_pct <= 0:
        return 0.0
    return min(balance * MAX_MARGIN_PCT / 100, balance * RISK_PER_TRADE / (stop_pct * lev))


def risk_pct(stop_pct: float, lev: float, balance: float = 100.0) -> float:
    """margin_for ile girilirse stop'ta kasanın yüzde kaçı gider."""
    return margin_for(stop_pct, lev, balance) * lev * stop_pct / 100 / balance * 100


MIN_GUVEN = float(os.getenv("ANALIST_MIN_GUVEN", "0.6"))
# Kısa süreli işlemlerde gürültü çok: yalnız emin olunan kurulumlar
MIN_GUVEN_MOD = {"kisa": max(MIN_GUVEN, float(os.getenv("ANALIST_MIN_GUVEN_KISA", "0.7")))}
MAX_UZAKLIK = {"kisa": 0.03, "orta": 0.08, "uzun": 0.20}  # alım bölgesinin güncel fiyata en fazla uzaklığı


def build_signal_tool(kb: KnowledgeBase, mode: str, created: list[int]):
    lo_h, hi_h = scanner.MODES[mode]["sure"]

    @beta_tool
    def sinyal_ver(
        sembol: str, yon: str, zaman_dilimi: str, giris_alt: float, giris_ust: float, stop: float,
        hedef1: float, hedef2: float, sure_saat: int, guven: float, gerekce: str, kaldirac: float = 1,
    ) -> str:
        """Bir LONG (alım) veya SHORT (açığa satış) fırsatı için sinyal oluşturur. Sistem Binance fiyatını birkaç saniyede bir izler; fiyat giriş bölgesine gelince kullanıcıya GİR mesajı gönderip girip girmediğini sorar, hedeflerde KAPAT, stop'ta STOP OL bildirimi gönderir.

        Args:
            sembol: Borsa paritesi, örn. SOL/USDT.
            yon: long (yükseliş beklentisi) veya short (düşüş beklentisi).
            zaman_dilimi: Kurulumun dayandığı ana zaman dilimi (1m, 5m, 15m, 1h, 4h, 1d).
            giris_alt: Giriş bölgesinin alt sınırı (her zaman giris_alt <= giris_ust).
            giris_ust: Giriş bölgesinin üst sınırı.
            stop: Zarar kes seviyesi. LONG'da giriş bölgesinin altında, SHORT'ta üstünde.
            hedef1: İlk kâr alma hedefi (pozisyonun yarısı). LONG'da girişin üstünde, SHORT'ta altında.
            hedef2: İkinci kâr alma hedefi (kalan yarı), hedef1'den daha uzakta.
            sure_saat: Sinyalin geçerlilik süresi, saat.
            guven: Kârla kapanma olasılığı tahmini, 0 ile 1 arası.
            gerekce: Kısa gerekçe: teknik kurulum, temel/haber durumu, kullanılan dersler.
            kaldirac: Önerilen kaldıraç 1-5 (vadeli). Güven ve volatiliteye göre seç; emin değilsen düşük tut.
                Sistem, likidasyon stop'tan güvenli uzaklıkta kalacak şekilde gerekirse düşürür.
        """
        yon = yon.strip().lower()
        if yon == "long":
            if not (stop < giris_alt <= giris_ust < hedef1 < hedef2):
                return "HATA: LONG'da sıralama stop < giris_alt <= giris_ust < hedef1 < hedef2 olmalı."
        elif yon == "short":
            if not (hedef2 < hedef1 < giris_alt <= giris_ust < stop):
                return "HATA: SHORT'ta sıralama hedef2 < hedef1 < giris_alt <= giris_ust < stop olmalı."
        else:
            return "HATA: yon 'long' veya 'short' olmalı."
        mid = (giris_alt + giris_ust) / 2
        risk = abs(mid - stop)
        rr1, rr2 = abs(hedef1 - mid) / risk, abs(hedef2 - mid) / risk
        if rr1 < 1.0 or rr2 < 2.0:
            return f"REDDEDİLDİ: ödül/risk yetersiz (hedef1 {rr1:.2f}R, hedef2 {rr2:.2f}R; en az 1R ve 2R gerekli)."
        stop_pct = risk / mid * 100
        lev = max(1.0, min(float(kaldirac or 1), safe_leverage(stop_pct)))
        if (yon == "short" or lev > 1) and not market_data.futures_symbol(sembol):
            if yon == "short":
                return f"REDDEDİLDİ: {sembol} Binance vadelide yok, short açılamaz."
            lev = 1.0
        need = MIN_GUVEN_MOD.get(mode, MIN_GUVEN)
        if guven < need:
            return f"REDDEDİLDİ: güven {guven} < en az {need}. Emin değilsen sinyal verme."
        if not lo_h <= sure_saat <= hi_h:
            return f"HATA: bu modda sure_saat {lo_h}-{hi_h} arasında olmalı."
        if any(s["sembol"] == sembol for s in kb.open_signals()):
            return f"REDDEDİLDİ: {sembol} için zaten açık bir sinyal var."
        price = market_data.last_price(sembol)
        if abs(mid / price - 1) > MAX_UZAKLIK[mode]:
            return f"HATA: giriş bölgesi güncel fiyattan ({price}) çok uzak; bu modda en fazla %{MAX_UZAKLIK[mode]*100:.0f}."
        bitis = (datetime.now(timezone.utc) + timedelta(hours=sure_saat)).isoformat(timespec="seconds")
        sid = kb.add_signal(
            sembol=sembol, yon=yon, kaldirac=lev, mod=mode, kurulum=f"claude|{mode}|{yon}", zaman_dilimi=zaman_dilimi, bitis=bitis, olusturma_fiyati=price,
            giris_alt=giris_alt, giris_ust=giris_ust, stop=stop, hedef1=hedef1, hedef2=hedef2,
            guven=guven, gerekce=gerekce,
        )
        created.append(sid)
        return f"{yon.upper()} {lev:g}x sinyal #{sid} oluşturuldu ve takibe alındı (güncel fiyat {price}, hedef1 {rr1:.1f}R, hedef2 {rr2:.1f}R)."

    return sinyal_ver


FIRSAT_TALIMAT = """Görev: FIRSAT TARAMASI ({mod_ad}).
{kaynak}
Her adayda "yon" alanı tarayıcının önerdiği yöndür (long/short); sen teyit et ya da reddet.
Her adayı ana zaman dilimi ({ana}) dışında {ek} ve üst zaman dilimi ({ust}) ile de incele,
önemli adaylarda haberlere ve web aramasına bak, bilgi tabanındaki dersleri kontrol et.

Sonra yalnızca gerçekten güçlü olan en fazla 3 fırsat için `sinyal_ver` aracını çağır.
ÖNEMLİ: Kurulum iyi ama şu anki fiyattan giriş kötüyse (aşırı alım/satım, destek-dirence yapışık,
stop çok geniş) adayı reddetme; daha iyi bir fiyattan PLAN yap: giriş bölgesini geri çekilme/tepki
seviyesine koyup `sinyal_ver` çağır (bölge güncel fiyata yakın sınır içinde olmalı). Sistem fiyat o
bölgeye gelince kullanıcıya haber verir; gelmezse sinyal kendiliğinden iptal olur. Böylece "bekle"
yerine "şu fiyata gelirse gir" diyebilirsin. Yine de yön belirsizse sinyal verme.
LONG'da stop'u yapının altına, hedefleri dirençlere; SHORT'ta stop'u yapının üstüne, hedefleri
desteklere koy. Son haberleri (özellikle adayın coini ve makro) mutlaka kontrol et ve kararına kat. Reddedilen sinyali kuralları
esnetmek için zorlamaya çalışma.

Raporu ÇOK kısa tut (telefonda okunacak, tablo/link yok). Biçim:
- Her aday için tek satır, en fazla 70 karakter: "✅/❌ SEMBOL yön — kısa neden".
- Sinyal verilmediyse en umut verici 1-2 aday için tek satırlık koşul: "👀 LTC: 98 altına inerse short".
- Son satır, en fazla 90 karakter, MUTLAKA şöyle başlasın: "🧭 KARAR: " + net hüküm
  (örn. "🧭 KARAR: 2 sinyal verdim, ETH short en güçlüsü" ya da "🧭 KARAR: Bugün işlem yok, Fed'i bekle").
Sinyal ayrıntılarını tekrar yazma (ayrıca gönderiliyor).

{mod_notu}
Sinyal performansın şimdiye kadar: {istatistik}

Adaylar:
{adaylar}"""


MOD_NOTU = {
    "pump": ("PUMP/DUMP AVI: coin birkaç dakikada sert hareket etti. Üç seçeneği tart: (1) momentum sürüyor -> "
             "küçük bir geri çekilmede ya da kırılım teyidinde LONG (zirveyi kovalama!), (2) hareket tükeniyor "
             "(uzun fitil, RSI aşırı, hacim düşüyor, fonlama çok pozitif) -> SHORT, (3) belirsiz -> sinyal verme. "
             "Hareketin nedenini web aramasıyla bul (listeleme, haber, hack, balina). Sebepsiz pump'larda dikkatli ol. "
             "Stop'u dar tut, hedefler 1-3 saatte ulaşılabilir olsun, sure_saat 1-6. Güven en az 0,7."),
    "kisa": ("KISA SÜRELİ İŞLEM (1-6 saat): hedefler 1-2 saatte ulaşılabilir olmalı (5m/15m ATR'ye göre "
             "gerçekçi, hedef1 genelde %0,8-2). Yalnız emin olduğun, trendi 1h ile aynı yönde ve hacimle "
             "desteklenen kurulumlarda sinyal ver; güven en az 0,7. Haber/FOMC saatine 1 saatten az kaldıysa "
             "sinyal verme. sure_saat 1-6 arası olmalı."),
}


def find_opportunities(kb: KnowledgeBase, mode: str = "orta", candidates: list[dict] | None = None,
                       tetik: str = "tarama", not_: str = "") -> tuple[str, list[dict]]:
    """Tüm piyasayı tara (ya da verilen adayları al), adayları Claude'a incelet, sinyalleri oluştur.

    tetik: tarama | anlik | haber — analiz günlüğüne yazılır (günlük sınır için).
    Dönüş: (kısa rapor metni, oluşturulan sinyaller)
    """
    tool_mode = mode
    if mode == "pump":
        tool_mode, mode = "pump", "kisa"
    cfg = scanner.MODES[mode]
    if candidates is None:
        uni = scanner.universe()
        cands = scanner.scan(mode, symbols=uni)
        kaynak = f"Tarayıcı borsadaki {len(uni)} likit pariteyi taradı; kural tabanlı puanı en yüksek adaylar aşağıda."
        if not cands:
            return f"{cfg['ad']}: {len(uni)} parite tarandı, eşiği geçen aday yok. Sinyal verilmedi.", []
    else:
        cands = candidates
        kaynak = "ANLIK FIRSAT: aşağıdaki aday(lar) az önce güçlü sinyal üretti." if tetik == "anlik" else \
            "HABER TETİKLİ: aşağıdaki coin(ler) son dakika haberinde geçti; haberi ve teknik görünümü birleştir." \
            if tetik == "haber" else "PUMP/DUMP: aşağıdaki coin birkaç dakikada sert hareket etti."
    if not_:
        kaynak += "\n" + not_
    compact = [
        {"sembol": c["sembol"], "yon": c.get("yon", "long"), "puan": c["puan"], "nedenler": c["nedenler"], "ust_trend": c["ust_trend"],
         cfg["ana"]: {k: c["ana"][k] for k in ("fiyat", "trend_rejimi", "ema", "rsi14", "macd", "atr_%",
                                              "hacim_orani", "seviyeler", "sinyaller")}}
        for c in cands
    ]
    created: list[int] = []
    tools = [*build_tools(kb, []), build_signal_tool(kb, mode, created), *SERVER_TOOLS]
    tools = [t for t in tools if getattr(t, "name", None) != "tahmin_kaydet"]
    user = FIRSAT_TALIMAT.format(
        mod_notu=MOD_NOTU.get(tool_mode, ""), mod_ad=cfg["ad"], kaynak=kaynak, ana=cfg["ana"], ek=", ".join(cfg["ek"]), ust=cfg["ust"],
        istatistik=json.dumps(kb.signal_stats(), ensure_ascii=False),
        adaylar=json.dumps(compact, ensure_ascii=False),
    )
    runner = llm.client().beta.messages.tool_runner(
        max_tokens=16000,
        system=_system(kb),
        tools=tools,
        messages=[{"role": "user", "content": f"Tarih: {datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC\n\n{user}"}],
        max_iterations=40,
        **llm.common(effort="high"),
    )
    final = runner.until_done()
    call_ts = now_iso()  # yalnız Claude gerçekten çalıştıysa günlük sayaca yaz
    for c in cands:
        kb.log_analysis(c["sembol"], tetik, call_ts)
    llm.check(final)
    report = llm.text_of(final)
    kb.add_note("rapor", report, baslik=f"Fırsat taraması {mode} {datetime.now(timezone.utc):%Y-%m-%d %H:%M}", kaynak=mode)
    return report, [kb.signal(i) for i in created]


MOD_ADI = {"kisa": "kısa süreli", "orta": "orta vade", "uzun": "uzun vade", "kural": "⚠️ kural tabanlı, Claude incelemedi"}


def signal_text(s: dict) -> str:
    mid = (s["giris_alt"] + s["giris_ust"]) / 2
    short = s.get("yon") == "short"
    pct = lambda x: abs(x / mid - 1) * 100  # noqa: E731
    lev = float(s.get("kaldirac") or 1)
    stop_pct = abs(s["stop"] / mid - 1) * 100
    lev_txt = f" {lev:g}x" if lev > 1 else ""
    head = f"📉{lev_txt} SHORT AÇ" if short else (f"📈{lev_txt} LONG AÇ" if lev > 1 else "📈 SPOT AL (LONG)")
    in_zone = s["giris_alt"] <= s["olusturma_fiyati"] <= s["giris_ust"]
    return (
        f"{head} #{s['id']} — {s['sembol']} ({s['zaman_dilimi']}, {MOD_ADI.get(s['mod'], s['mod'])})\n"
        f"{'Short' if short else 'Alım'} bölgesi: {fmt(s['giris_alt'])} – {fmt(s['giris_ust'])}  (şu an {fmt(s['olusturma_fiyati'])})\n"
        f"🛑 Stop: {fmt(s['stop'])}  (-%{pct(s['stop']):.1f})\n"
        + ("🎯 Hedef: sabit hedef yok. Stop fiyatın arkasından gelir (iz süren stop); trend bitince stop olur.\n"
           if s.get("iz_bastan") else "")
        + ("" if s.get("iz_bastan") else f"🎯 Hedef 1: {fmt(s['hedef1'])}  (+%{pct(s['hedef1']):.1f})\n")
        + ("" if s.get("iz_bastan") else
           f"🎯 Hedef 2: iz süren stop (kalan yarı büyük harekete kadar taşınır, en fazla +%{pct(s['hedef2']):.0f})\n"
           if s.get("iz_mesafe") else f"🎯 Hedef 2: {fmt(s['hedef2'])}  (+%{pct(s['hedef2']):.1f})\n")
        + f"Güven: %{s['guven']*100:.0f} · ⏱ İşlem süresi: ~{_hours(s)} saat (en geç {_tr_time(s['bitis'])})\n"
        f"Neden: {_short(s['gerekce'], 220)}\n"
        f"💼 Kasa yönetimi: 100$ kasada en fazla {margin_for(stop_pct, lev):.0f}$ teminat"
        f"{f' × {lev:g}x' if lev > 1 else ''} (stop olursa kasanın %{risk_pct(stop_pct, lev):.1f}'i gider)\n"
        + (f"Kaldıraçta %{100 / lev:.0f} ters hareket likidasyon demek; stop %{stop_pct:.1f}'te. Stop'u borsaya MUTLAKA gir.\n"
           if lev > 1 or short else "")
        + ("Fiyat şu an bölgede. İşleme girersen aşağıdan bildir, takip edeyim."
           if in_zone else "Fiyat bölgeye gelince GİR mesajı atıp girip girmediğini soracağım.")
    )


def _tr_time(iso: str) -> str:
    """UTC zamanı Türkiye saatine (UTC+3) çevirir."""
    t = datetime.fromisoformat(iso).astimezone(timezone(timedelta(hours=3)))
    return t.strftime("%d.%m %H:%M")


def _hours(s: dict) -> str:
    h = (datetime.fromisoformat(s["bitis"]) - datetime.fromisoformat(s["olusturma"])).total_seconds() / 3600
    return f"{h:.0f}"


def _short(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1].rsplit(" ", 1)[0] + "…"


def short_summary(report: str, n_lines: int = 9) -> str:
    """Raporun '## KISA' bölümünü (yoksa ilk satırları) döndürür."""
    import re
    m = re.search(r"^#+\s*KISA\s*$(.*?)(?=^#+\s|\Z)", report, re.M | re.S | re.I)
    body = m.group(1) if m else report
    lines = [ln.strip().lstrip("-* ").strip() for ln in body.splitlines()]
    lines = [ln.replace("**", "") for ln in lines if ln and not ln.startswith(("#", "|", "---"))]
    lines = [ln for ln in lines if "tavsiyesi değildir" not in ln.lower()]
    verdict = [ln for ln in lines if "KARAR" in ln.upper()[:14]]
    keep = [ln for ln in lines if ln not in verdict][: n_lines - len(verdict[-1:])]
    return "\n".join([_short(ln, 160) for ln in keep] + verdict[-1:])  # karar satırı asla kesilmez


class HaberYorumu(BaseModel):
    coin: str = Field(description="Etkilenen coin sembolü (BTC, ETH, SOL...) ya da genel piyasa için 'PİYASA'")
    etki: str = Field(description="olumlu, olumsuz veya nötr")
    yorum: str = Field(description="Türkçe, en fazla 12 kelime: ne oldu ve fiyata etkisi")


class HaberOzeti(BaseModel):
    yorumlar: list[HaberYorumu] = Field(description="Önemli olanlar, her biri tek satır; aynı konudaki haberleri birleştir")
    genel: str = Field(description="Türkçe tek cümle: kullanıcı ne yapmalı (örn. 'Long açma, FOMC'yi bekle')")


def brief_news(items: list[dict], title: str = "🚨 SON DAKİKA") -> str:
    """Son dakika haberlerini tek, kısa, yorumlu bir mesaja çevirir."""
    resp = llm.client().beta.messages.parse(
        max_tokens=1500,
        messages=[{"role": "user", "content": (
            "Kripto piyasası için son dakika haberleri aşağıda. Kullanıcı telefonda okuyacak ve haber özeti değil "
            "senin yorumunu istiyor. Önemsizleri at, aynı konuyu birleştir, en fazla 4 madde yaz.\n\n"
            + json.dumps([{"kaynak": i["kaynak"], "baslik": i["baslik"]} for i in items], ensure_ascii=False))}],
        output_format=HaberOzeti,
        **llm.common(effort="low"),
    )
    llm.check(resp)
    o: HaberOzeti = resp.parsed_output
    icon = {"olumlu": "🟢", "olumsuz": "🔴"}
    lines = [title] + [f"{icon.get(y.etki.lower(), '⚪')} {y.coin}: {y.yorum}" for y in o.yorumlar[:4]]
    return "\n".join(lines + [f"🧭 {o.genel}"])


def _system(kb: KnowledgeBase) -> list[dict]:
    return [
        {"type": "text", "text": SYSTEM},
        {
            "type": "text",
            "text": "## Kendi çalışma kitabın (tecrübeyle güncellenir — uy)\n" + (kb.playbook() or ""),
            "cache_control": {"type": "ephemeral"},
        },
    ]


def analyze(sembol: str, kb: KnowledgeBase, ek_talimat: str = "") -> str:
    recorded: list[int] = []
    system = _system(kb)
    stats = kb.stats()
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    user = (
        f"Tarih: {today}\nSembol: {sembol}\n"
        f"Geçmiş tahmin performansın: {json.dumps(stats, ensure_ascii=False)}\n\n"
        "Tam analiz yap ve raporunu yaz." + (f"\nEk talimat: {ek_talimat}" if ek_talimat else "")
    )
    runner = llm.client().beta.messages.tool_runner(
        max_tokens=16000,
        system=system,
        tools=[*build_tools(kb, recorded), *SERVER_TOOLS],
        messages=[{"role": "user", "content": user}],
        max_iterations=30,
        **llm.common(effort="high"),
    )
    final = runner.until_done()
    llm.check(final)
    report = llm.text_of(final)
    if not recorded:
        report += "\n\n> Not: Bu analizde tahmin kaydedilmedi."

    config.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    path = config.REPORTS_DIR / f"{datetime.now(timezone.utc):%Y%m%d-%H%M}-{sembol.replace('/', '')}.md"
    path.write_text(report, encoding="utf-8")
    kb.add_note("rapor", report, baslik=f"{sembol} analizi {today}", kaynak=sembol)
    return str(path)
