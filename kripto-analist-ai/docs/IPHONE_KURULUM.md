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
| `/firsat` | Bütün piyasayı tarar, al-sat fırsatı bulur (1 sa / 4 sa grafikler) |
| `/firsat kisa` | 1, 5 ve 15 dakikalık grafiklerde fırsat |
| `/firsat uzun` | Günlük grafiklerde fırsat |
| `/sinyaller` | Takipteki sinyaller |
| `/iptal 12` | 12 numaralı sinyali takipten çıkar |
| `/giris 12 56.4` | 12 numaralı işleme 56.4'ten girdim (buton yerine) |
| `/cikis 12` | 12 numaralı işlemden çıktım |

### Anlık fırsat ve pozisyon takibi nasıl çalışır?

1. Bot her 15 dakikada bir bütün piyasayı tarar. Çok güçlü bir **LONG** (yükseliş) ya da **SHORT** (düşüş) kurulumu görürse Claude'a haberlerle birlikte inceletir ve size **⚡ fırsat** mesajı atar.
2. Fiyat giriş bölgesine gelince "🟢 LONG GİR" ya da "🔴 SHORT GİR" yazar ve **✅ Girdim / ❌ Girmedim** butonlarını gösterir.
3. **Girdim**e basarsanız pozisyonunuz takibe alınır. Hedef 1'de "ŞİMDİ YARISINI SAT/KAPAT", hedef 2'de "ŞİMDİ SAT/KAPAT", stop'ta "🛑 ŞİMDİ STOP OL" mesajı gelir. Erken çıkarsanız **🚪 Çıktım** butonuna ya da `/cikis 12`ye basın.
4. Son dakika haberinde pozisyonunuzun olduğu coin geçerse hemen uyarır ve haberi grafikle birlikte değerlendirip "KAPAT" ya da "KORU" der.

### Pump/dump avcısı ve kaldıraç

- Bot her dakika bütün coinlere bakar. Bir coin 5 dakikada %4 ya da 15 dakikada %7 hareket ederse hemen "🚀 PUMP" / "💥 DUMP" mesajı atar ve inceler: hareket sürecek mi (long), yoruldu mu (short), yoksa uzak mı durmalı.
- Her sinyalde kaldıraç önerisi vardır (en fazla **5x**). Kaldıraç stop mesafesine göre seçilir: likidasyon her zaman stop'un en az 3 katı uzakta kalır.
- "💼 Kasa yönetimi" satırı, stop olursanız kasanızın yalnız %2'sini kaybedeceğiniz teminatı söyler (100$ kasaya göre; kasanız 500$ ise 5 ile çarpın).

⚠️ Short, vadeli (futures) işlemdir. Kaldıraç kullanacaksanız düşük tutun (en fazla 2-3x) ve stop emrini mutlaka borsaya da girin. Bot emir göndermez, siz işlem yaparsınız. Günde en fazla 12 anlık inceleme yapılır (Claude kredisini korumak için); `ANALIST_MAX_ANALIZ_GUN` ile değiştirilebilir.
| `/analiz BTC` | Tek coin için tam analiz; rapor mesaj + dosya olarak gelir |
| `/analiz ETH FOMC'ye odaklan` | Ek talimatlı analiz |
| `/haberler` veya `/haberler ETF` | Son haberler (28 global, makro ve Türkçe kaynak) |
| `/piyasa` | Korku/Açgözlülük endeksi, BTC hakimiyeti, trend coinler, fonlama oranları |
| `/kaynaklar` | Hangi haber kaynağının çalıştığı |
| PDF kitap gönderin | Okur, ders çıkarır |
| `/ogren` | Kapanan sinyallerden ders çıkarır, kurallarını günceller |
| `/guncelle` | Yeni sürümü indirir, botu yeniden başlatır (Termius gerekmez) |
| `/kurallar` · `/istatistik` | Öğrendikleri, kazanma oranı ve toplam kâr/zarar |

**Sinyal nasıl işler?** Her fırsatta size alım bölgesi, stop, hedef 1 ve hedef 2 gelir. Bot fiyatı
Binance fiyatını 15 saniyede bir izler ve şu mesajları atar:
🟢 **AL** (fiyat alım bölgesine geldi) → 💰 **HEDEF 1** (yarısını sat, stop'u girişe çek) →
🎯 **SAT** (hedef 2) veya 🔴 **ZARARI KES** (stop). Her kapanan sinyalden ders çıkarıp kurallarını günceller.

Bot ayrıca her 4 saatte bir piyasayı kendiliğinden tarar (ayarlanabilir) ve haberleri 10 dakikada
bir kontrol edip önemli bir gelişmede (hack, ETF/SEC kararı, yasak, Fed faiz kararı vb.) 🚨 SON DAKİKA bildirimi atar.

## Sık sorulanlar
- **Ayar değiştirmek:** sunucuda `nano /etc/kripto-analist.env` → kaydet → `systemctl restart kripto-analist`
  - `ANALIST_OTOMATIK_TARAMA=kisa:1,orta:4,uzun:24` → hangi vadede kaç saatte bir tarasın (boş = kapalı).
    Kısa vadeyi sık taratmak Claude ücretini artırır.
  - `ANALIST_MIN_GUVEN=0.65` → daha az ama daha seçici sinyal.
  - `ANALIST_TARAMA_ADET=120` → hacme göre ilk kaç coin taransın.
  - `ANALIST_SON_DAKIKA_ESIK=4` → daha az son dakika bildirimi (varsayılan 3).
  - `ANALIST_EK_KAYNAK=Site Adı|https://site.com/feed` → kendi haber kaynağınızı ekleyin.
- **Güncellemek:** Telegram'da `/guncelle` yazın (veya 5. adımdaki komutu tekrar çalıştırın).
- **Hata görmek:** `journalctl -u kripto-analist -n 50`
- **Yatırım tavsiyesi değildir.** Bot emir göndermez.
