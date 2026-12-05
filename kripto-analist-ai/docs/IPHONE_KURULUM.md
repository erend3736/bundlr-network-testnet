# iPhone'dan Kurulum (bilgisayar gerekmez)

Program kiralık bir sunucuda 7/24 çalışır; siz iPhone'daki **Telegram** üzerinden konuşursunuz.
Toplam süre: ~20 dakika.

## 1. Telegram botu oluşturun (2 dk)
1. Telegram'da **@BotFather**'ı açın → `/newbot` yazın.
2. Bota bir ad ve sonu `bot` ile biten bir kullanıcı adı verin (örn. `erenkripto_bot`).
3. BotFather size `123456789:AA...` gibi bir **anahtar** verir. Kopyalayıp Notlar'a kaydedin.

## 2. Claude API anahtarı alın (5 dk)
1. Safari'de **console.anthropic.com** → hesap açın (claude.ai hesabından ayrıdır).
2. *Billing* bölümünden kredi yükleyin ve bir **aylık harcama limiti** koyun.
3. *API Keys* → *Create Key* → anahtarı (`sk-ant-...`) kopyalayıp Notlar'a kaydedin.

## 3. Sunucu kiralayın (5 dk)
Herhangi bir sağlayıcı olur; en kolayı **DigitalOcean** veya **Hetzner** (Safari'den):
- İşletim sistemi: **Ubuntu 24.04**
- Boyut: en küçük plan (1 GB RAM) yeterli
- Konum: Frankfurt/Amsterdam (ABD konumu seçmeyin: Binance ABD'den erişime kapalıdır)

## 4. Sunucuya bağlanın
- **DigitalOcean:** sunucu sayfasında **Console** düğmesi → tarayıcıda terminal açılır.
- **Hetzner:** sunucu sayfasında **>_ Console** simgesi.
- Ya da App Store'dan ücretsiz **Termius** uygulaması (sunucu IP'si + root şifresi).

## 5. Tek komutla kurun
Açılan terminale şunu yapıştırın:

```bash
curl -fsSL https://raw.githubusercontent.com/erend3736/bundlr-network-testnet/claude/quirky-planck-4hqcys/kripto-analist-ai/kur.sh | bash
```

Sizden sırayla Telegram bot anahtarını ve Claude API anahtarını ister (yazarken görünmez,
normaldir). Kullanıcı kimliği sorusunu **boş bırakın**.

## 6. Botu kendinize kilitleyin
1. Telegram'da botunuzu açın → `/kimlik` yazın → bir numara gönderir.
2. Sunucu terminaline kurulumun sonunda gösterilen `sed ...` komutunu, `NUMARANIZ` yerine o numarayı yazarak yapıştırın.

Artık bot yalnızca size cevap verir (başkaları API kredinizi harcayamaz).

## 7. Kullanım
| Telegram'a yazın | Ne olur |
|---|---|
| `/start` | Komut listesi |
| `/analiz BTC` | Tam analiz; rapor mesaj + dosya olarak gelir |
| `/analiz ETH FOMC'ye odaklan` | Ek talimatlı analiz |
| `/haberler` veya `/haberler ETF` | Son haberler |
| PDF kitap gönderin | Okur, ders çıkarır |
| `/ogren` | Tahminlerini puanlar, kurallarını günceller |
| `/kurallar` · `/istatistik` | Öğrendikleri ve isabet oranı |

Bot ayrıca her 4 saatte bir BTC, ETH ve SOL'u kendiliğinden analiz edip size gönderir.

## Sık sorulanlar
- **Ayar değiştirmek:** sunucuda `nano /etc/kripto-analist.env` → kaydet → `systemctl restart kripto-analist`
  (örn. `ANALIST_OTOMATIK_SAAT=0` otomatik analizi kapatır, `ANALIST_IZLEME` listesini değiştirir).
- **Güncellemek:** 5. adımdaki komutu tekrar çalıştırın.
- **Hata görmek:** `journalctl -u kripto-analist -n 50`
- **Yatırım tavsiyesi değildir.** Bot emir göndermez.
