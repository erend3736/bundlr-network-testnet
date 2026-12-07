# Kripto Analist AI

Kripto piyasasını **teknik** ve **temel** analizle inceleyen, haberleri okuyup yorumlayan,
borsa/kripto **kitaplarını okuyup ders çıkaran** ve kendi tahminlerini puanlayarak
**kendini sürekli geliştiren** bir yapay zeka ajanı. Claude (Anthropic API) üzerine kuruludur.

> ⚠️ Yatırım tavsiyesi değildir. Sistem emir göndermez, yalnızca analiz ve tahmin üretir.

Ayrıntılı mimari: [docs/TASARIM.md](docs/TASARIM.md)

📱 **iPhone/telefondan kullanmak için:** [docs/IPHONE_KURULUM.md](docs/IPHONE_KURULUM.md) — Telegram botu olarak 7/24 sunucuda çalışır.

## Nasıl çalışır?

1. **Haber tara** — 28 global kripto, ekonomi/makro (Fed, SEC) ve Türkçe kaynak 10 dakikada bir taranır; önemli gelişmelerde son dakika bildirimi gelir. Korku/Açgözlülük, BTC hakimiyeti ve fonlama oranları da izlenir.
2. **Kitap oku** — `kutuphane/` klasöründeki kitaplar bölüm bölüm okunur, uygulanabilir dersler çıkarılır.
3. **Fırsat taraması** — Borsadaki tüm likit coinler 1m'den 1w'ye kadar zaman dilimlerinde taranır; en iyi adayları Claude derinlemesine inceler ve yalnız güçlü olanlar için alım bölgesi + stop + iki hedefli sinyal verir (LONG ve SHORT). Güçlü bir kurulum çıkınca anlık bildirim gelir. Sinyaller 15 saniyede bir izlenir; giriş bölgesinde "Girdin mi?" diye sorar, girdiyseniz pozisyonunuzu takip edip hedefte "ŞİMDİ SAT/KAPAT", stop'ta "ŞİMDİ STOP OL" der. Haberde pozisyonunuzun coini geçerse uyarır.
4. **Tek coin analizi** — Ajan; çoklu zaman dilimi indikatörleri, haberler, web araması, kitap dersleri ve geçmiş hatalarını birleştirip Markdown rapor yazar ve ölçülebilir bir tahmin kaydeder.
5. **Öğren** — Kapanan sinyaller ve süresi dolan tahminler gerçek fiyatla puanlanır; Claude her sonuçtan ders çıkarır ve **playbook**'unu (kendi kural kitabı) yeniden yazar. Sonraki analizler yeni playbook ile yapılır.

## Kurulum

```bash
cd kripto-analist-ai
pip install -r requirements.txt
ant auth login        # veya: export ANTHROPIC_API_KEY=...
```

## Kullanım

```bash
python -m analist.cli firsat orta                     # bütün piyasada al-sat fırsatı (kisa | orta | uzun)
python -m analist.cli takip                           # sinyalleri izle: AL / HEDEF / SAT / STOP
python -m analist.cli sinyaller
python -m analist.cli haber-tara
python -m analist.cli kitap-oku                       # kutuphane/ içindeki yeni kitaplar
python -m analist.cli analiz BTC/USDT
python -m analist.cli analiz ETH/USDT --talimat "Önümüzdeki FOMC kararına odaklan"
python -m analist.cli ogren                           # tahminleri puanla + playbook güncelle
python -m analist.cli playbook                        # ajanın güncel kuralları
python -m analist.cli istatistik                      # isabet oranı, Brier skoru
python -m analist.cli calistir --aralik-saat 4        # hepsini sürekli döngüde çalıştır
```

Raporlar `raporlar/`, bilgi tabanı `veri/bilgi.db` altına yazılır.

## Ayarlar (ortam değişkenleri)

| Değişken | Varsayılan |
|---|---|
| `ANALIST_MODEL` | `claude-opus-5-5` |
| `ANALIST_BORSA` | `binance` (ccxt'nin desteklediği herhangi bir borsa) |
| `ANALIST_IZLEME` | `BTC/USDT,ETH/USDT,SOL/USDT` |
| `ANALIST_DB`, `ANALIST_KUTUPHANE`, `ANALIST_RAPORLAR` | proje içi klasörler |

## Modüller

| Dosya | Görev |
|---|---|
| `analist/scanner.py` | Tüm likit USDT paritelerini tarar, kural tabanlı puanla aday seçer |
| `analist/tracker.py` | Sinyalleri Binance fiyatıyla 15 saniyede bir izler: AL, hedef 1, SAT, stop olayları |
| `analist/technical.py` | EMA, RSI, MACD, Bollinger, ATR, destek/direnç, trend rejimi, sinyaller |
| `analist/market_data.py` | ccxt ile mum ve fiyat verisi |
| `analist/news.py` | Paralel RSS haber toplayıcı + son dakika önem puanı |
| `analist/market_overview.py` | Korku/Açgözlülük, toplam piyasa, BTC hakimiyeti, trend coinler, fonlama |
| `analist/knowledge.py` | SQLite + FTS5 bilgi tabanı (dersler, haberler, tahminler, playbook) |
| `analist/agent.py` | Claude ajanı + araçlar (teknik görünüm, haberler, bilgi arama, tahmin kaydı, web arama/okuma) |
| `analist/library.py` | Kitap okuma ve yapılandırılmış ders çıkarma |
| `analist/learning.py` | Tahmin puanlama, hata dersleri, playbook güncelleme |
| `analist/cli.py` | Komut satırı ve sürekli döngü |
| `analist/telegram_bot.py` | Telegram botu (telefondan kullanım, otomatik raporlar) |
| `kur.sh` | Sunucuya tek komutla kurulum (systemd hizmeti) |

## Test

```bash
python -m pytest tests     # ağ ve API anahtarı gerektirmez
```
