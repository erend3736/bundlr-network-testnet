"""Analist ajan: Claude, araçlarla teknik + temel analiz yapar ve ölçülebilir tahmin kaydeder."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

from anthropic import beta_tool

from . import config, llm, market_data, technical
from .knowledge import KnowledgeBase

SYSTEM = """Sen deneyimli, disiplinli bir kripto piyasası analistisin. Hem teknik hem temel analiz yaparsın,
okuduğun kitaplardan ve kendi geçmiş hatalarından öğrendiklerini uygularsın.

Çalışma ilkelerin:
- Fiyat, indikatör ve seviye rakamlarını yalnızca araçlardan al; asla tahminle rakam yazma.
- Önce büyük zaman dilimi (1d), sonra 4h ve 1h teknik görünümüne bak.
- Temel tarafta son haberleri oku; önemli olanları web araması ile doğrula ve güncel gelişmeleri
  (regülasyon, ETF akışları, makro takvim, borsa/proje olayları, token kilit açılımları) ara.
- `bilgi_ara` ile ilgili kitap derslerini ve benzer durumlardaki geçmiş hatalarını kontrol et;
  bir dersi kullandığında kaynağını (kitap adı) belirt.
- Boğa, ayı ve yatay senaryoları tetikleyici ve geçersizlik seviyeleriyle yaz.
- Analizin sonunda `tahmin_kaydet` aracını tam bir kez çağır. Güvenin düşükse yön "yatay" ve
  düşük güven ver; kalibrasyonun puanlanacak.
- Raporu Türkçe, Markdown olarak yaz: Özet · Teknik Görünüm · Temel/Haber Görünümü ·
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
            zaman_dilimi: Mum aralığı: 15m, 1h, 4h, 1d veya 1w.
        """
        try:
            df = market_data.ohlcv(sembol, zaman_dilimi, limit=300)
            return json.dumps(technical.snapshot(df), ensure_ascii=False)
        except Exception as exc:
            return f"HATA: {exc}"

    @beta_tool
    def son_haberler(anahtar_kelime: str = "", adet: int = 25) -> str:
        """RSS kaynaklarından toplanmış en son kripto haberlerini döndürür.

        Args:
            anahtar_kelime: İsteğe bağlı filtre (örn. 'bitcoin', 'ETF', 'SEC'). Boşsa tüm haberler.
            adet: En fazla kaç haber döneceği (1-60).
        """
        rows = kb.recent_news(limit=max(1, min(adet, 60)), keyword=anahtar_kelime or None)
        return json.dumps(rows, ensure_ascii=False) if rows else "Kayıtlı haber yok; web aramasını kullan."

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

    return [teknik_gorunum, son_haberler, bilgi_ara, tahmin_kaydet]


def analyze(sembol: str, kb: KnowledgeBase, ek_talimat: str = "") -> str:
    recorded: list[int] = []
    system = [
        {"type": "text", "text": SYSTEM},
        {
            "type": "text",
            "text": "## Kendi çalışma kitabın (tecrübeyle güncellenir — uy)\n" + (kb.playbook() or ""),
            "cache_control": {"type": "ephemeral"},
        },
    ]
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
