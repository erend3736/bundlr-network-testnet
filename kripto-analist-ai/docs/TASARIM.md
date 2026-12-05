# Kripto Analist AI — Tasarım Belgesi

> **Uyarı:** Bu sistem bir analiz ve araştırma asistanıdır, yatırım tavsiyesi vermez ve
> otomatik alım-satım yapmaz. Ürettiği her yorum olasılıksal bir görüştür; son karar ve
> risk her zaman kullanıcıya aittir.

## 1. Amaç

Kripto (ve genel borsa) piyasalarını sürekli izleyen, şu dört işi bir arada yapan bir yapay zeka:

| Yetenek | Ne yapar |
|---|---|
| **Teknik analiz** | Borsadan mum (OHLCV) verisi çeker; RSI, MACD, EMA 20/50/200, Bollinger, ATR, hacim, destek/direnç ve trend rejimini hesaplar. |
| **Temel analiz** | Haber kaynaklarını (RSS) ve canlı web aramasını tarar; regülasyon, ETF akışları, makro veriler, ağ/proje gelişmeleri, tokenomik ve on-chain haberlerini okur ve yorumlar. |
| **Kitap okuma** | `kutuphane/` klasörüne konan kripto/borsa kitaplarını (PDF, TXT, MD) bölüm bölüm okur; her bölümden uygulanabilir **dersler** çıkarır ve bilgi tabanına yazar. |
| **Sürekli gelişme** | Yaptığı her tahmini kaydeder, süresi dolunca gerçekleşen fiyatla karşılaştırır, hatalarından ders çıkarır ve kendi **çalışma kitabını (playbook)** günceller. |

## 2. Mimari

```
                    ┌────────────────────────────────────────────┐
                    │              ZAMANLAYICI (cli.py)          │
                    │  haber-tara · analiz · ogren · kitap-oku   │
                    └───────┬───────────┬───────────┬────────────┘
                            │           │           │
         ┌──────────────────▼──┐  ┌─────▼──────┐  ┌─▼──────────────────┐
         │  VERİ KATMANI       │  │  AJAN      │  │  ÖĞRENME KATMANI   │
         │ market_data.py ─────┼─►│ agent.py   │◄─┤ library.py (kitap) │
         │ technical.py        │  │ Claude +   │  │ learning.py        │
         │ news.py (RSS)       │  │ araçlar    │  │ (tahmin değerlen-  │
         └─────────────────────┘  └─────┬──────┘  │  dirme, playbook)  │
                                        │         └─────────┬──────────┘
                            ┌───────────▼───────────────────▼──┐
                            │  BİLGİ TABANI (knowledge.py)     │
                            │  SQLite + FTS5 tam metin arama   │
                            │  · kitap dersleri  · haberler    │
                            │  · tahmin günlüğü  · playbook    │
                            │  · analiz raporları              │
                            └──────────────────────────────────┘
```

### 2.1 Ajan (agent.py)

Claude modeli bir araç döngüsünde (Anthropic Python SDK tool runner) çalışır ve
neye ihtiyaç duyduğuna kendisi karar verir. Kullandığı araçlar:

| Araç | Tür | Görev |
|---|---|---|
| `teknik_gorunum` | yerel | Sembol + zaman dilimi için indikatör özetini döndürür (birden çok zaman dilimi çağrılabilir). |
| `son_haberler` | yerel | Bilgi tabanındaki son haberleri (RSS'ten toplanmış) döndürür. |
| `bilgi_ara` | yerel | Kitap dersleri, geçmiş hatalar ve eski raporlarda tam metin arama yapar. |
| `tahmin_kaydet` | yerel | Yapılandırılmış tahmini (yön, hedef, geçersizlik seviyesi, süre, güven) günlüğe yazar. |
| `web_search` | sunucu | Anthropic'in web arama aracı: güncel haber, regülasyon, makro takvim. |
| `web_fetch` | sunucu | Arama sonucundaki makaleyi tam metin okur. |

Sistem isteminin sabit kısmına **playbook** (kendi öğrendiği kurallar) eklenir. Böylece her
gelişme döngüsü bir sonraki analizin davranışını doğrudan değiştirir.

### 2.2 Analiz akışı

1. Çoklu zaman dilimi teknik görünüm (ör. 1g → 4s → 1s): trend rejimi, momentum, volatilite, kilit seviyeler.
2. Temel/haber taraması: son 24–72 saatin olayları; web aramasıyla doğrulama.
3. Bilgi tabanından ilgili kitap dersleri ve benzer durumlardaki geçmiş hatalar.
4. Senaryolar: boğa / ayı / yatay — her biri için tetikleyici ve geçersizlik seviyesi.
5. Tek bir ölçülebilir tahmin kaydı (`tahmin_kaydet`) + Markdown rapor (`raporlar/`).

### 2.3 Kitap okuma (library.py)

- PDF → `pypdf` ile metin; TXT/MD doğrudan okunur.
- Metin ~12 bin karakterlik bölümlere ayrılır. Her bölüm için Claude yapılandırılmış çıktı
  (Pydantic şeması) döndürür: başlık, özet, **dersler** (kural + ne zaman geçerli + ne zaman
  geçersiz), anahtar kavramlar.
- Dersler bilgi tabanına kaynak (kitap adı, bölüm) bilgisiyle yazılır; ajan bunları
  `bilgi_ara` ile atıf yaparak kullanır.
- Okunan dosyalar özet (hash) ile işaretlenir, aynı kitap iki kez okunmaz.

### 2.4 Kendini geliştirme döngüsü (learning.py)

```
tahmin kaydedilir ──► süre dolar ──► gerçek fiyat çekilir ──► puanlama
       ▲                                                        │
       │                                                        ▼
   playbook ◄── Claude: "neden haklı/haksız çıktım?" ◄── sonuç + o anki gerekçe
```

- **Puanlama:** yön isabeti, hedefe/geçersizlik seviyesine hangisinin önce dokunduğu,
  güven kalibrasyonu (Brier skoru).
- **Yansıtma:** Claude, sonucu tahmin anındaki gerekçesiyle karşılaştırır ve yapılandırılmış
  bir "ders" üretir (ör. "Fonlama oranı aşırı pozitifken kırılım sinyallerine güveni düşür").
- **Playbook güncellemesi:** Tüm dersler + istatistikler (isabet oranı, kalibrasyon) Claude'a
  verilir; Claude playbook'u yeniden yazar: kanıtlanan kurallar kalır, çürütülenler silinir,
  yeni kurallar eklenir. Her sürüm saklanır (geri alınabilir).
- Böylece sistem "okuduğu kitaplar" ile "yaşadığı tecrübe" arasında köprü kurar: kitaptan
  gelen bir kural, piyasada tutmuyorsa playbook'ta zayıflatılır.

### 2.5 Güncel kalma

- `haber-tara` her saat RSS kaynaklarını çeker (CoinDesk, Cointelegraph, The Block, Decrypt…).
- Analiz sırasında ajan web aramasıyla en yeni gelişmeleri ayrıca doğrular.
- `kutuphane/` klasörüne yeni kitap bırakmak yeterli; `kitap-oku` yalnız yenileri işler.

## 3. Model ve API tercihleri

- Model: `claude-opus-5-5`, uyarlanabilir düşünme (varsayılan), `effort: high` (analiz),
  `effort: medium` (kitap bölümü özetleri gibi yüksek hacimli işler).
- Güvenlik sınıflandırıcısı bir isteği reddederse sunucu tarafı yedek model devreye girer
  (`fallbacks: "default"`).
- Sabit sistem istemi + playbook önbelleğe alınır (prompt caching) → tekrarlayan analizlerde maliyet düşer.
- Kimlik bilgisi: `ant auth login` veya `ANTHROPIC_API_KEY`.

## 4. Riskler ve sınırlar

- **Halüsinasyon:** Rakamlar her zaman araçlardan gelir; model fiyat uyduramaz, raporda kaynak gösterir.
- **Aşırı uyum (overfitting):** Playbook kuralları en az N tahminle desteklenmeden "kanıtlanmış" sayılmaz.
- **Telif:** Kitapların tam metni dışarı aktarılmaz; yalnız özet ve dersler saklanır. Yasal olarak sahip olduğunuz kitapları kullanın.
- **Alım-satım yok:** Sistem emir göndermez. İleride eklenirse insan onayı zorunlu olmalıdır.

## 5. Yol haritası

1. ✅ İskelet: veri, indikatörler, bilgi tabanı, ajan, kitap okuma, öğrenme döngüsü.
2. On-chain veri (Glassnode / CryptoQuant API), fonlama oranı & açık pozisyon (ccxt türev uçları).
3. Geriye dönük test (backtest) ile playbook kurallarını tarihsel veride doğrulama.
4. Telegram/e-posta bildirimleri, web panosu.
5. Vektör arama (embedding) ile daha iyi bilgi geri çağırma.
