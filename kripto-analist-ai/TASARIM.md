
## Olasılıkla öğrenme ve korumalar (ücretsiz)

- **stats.py** — Bütün öğrenme kararları buradan geçer. Az örnekte karar yok; ortalama R'nin güven aralığı
  tamamen sıfırın altındaysa "kötü", üstündeyse "iyi", arada kalırsa "belirsiz (şans olabilir)". 1-2 sonuç
  davranışı değiştirmez.
- **backtest.py** — Günde bir: en likit 12 coinde son 14 günün 5 dk mumlarıyla kural planları, canlı
  takipçinin (`tracker.step`) aynısıyla simüle edilir. Komşu ayarlar denenir; yeni ayar ancak verinin iki
  ayrı yarısında da anlamlı biçimde daha iyiyse benimsenir. Saat dilimleri ve BTC filtresi de ölçülür.
  Rastgele fiyat verisinde ortalama ≈ 0R çıkar (simülasyon sonuçları şişirmez).
- **guard.py** — Otomatik sinyal öncesi son kontrol: art arda 3 zararda 12 saat mola (kayıp freni), BTC son
  1 saatte sert ters giderse işlem yok (eşik öğrenilir), geçmiş veride anlamlı biçimde zarar ettiren saatler.
- **watch.py** — "Şimdi girme, şu olursa gir": pump/dump sonrası %38-62 geri çekilme bölgesi ve kötü/iyi
  haber sonrası 2 saatlik takip. Plan yalnız grafik de teyit ederse verilir; sonuçlar ayrı kurulum
  anahtarlarıyla (`kural|cekilme|…`, `kural|haber|…`) öğrenilir.
- **report.py** — Haftalık karne (pazar 20:00) ve `/karne`; geçmiş veri sonuçları `/gecmis`.

### Üç vade, komisyon, dipten alım ve kredi tasarrufu

- Ücretsiz kural planları ve geçmiş veri denemesi üç vadede: kısa (5 dk grafik, 14 gün), orta (1 saatlik,
  ~4 ay), uzun (günlük, ~3 yıl). Her vadenin ayarı ayrı öğrenilir (`rule_params.load(kb, mod)`).
- Geçmiş veri denemesinde R komisyon düşülmüş (net) hesaplanır. Bir vade komisyon sonrası kanıtlanmış
  zarar ettiriyorsa o vadede ücretsiz plan verilmez (`backtest.mode_ok`). Mum içinde sıra belirsizse
  temkinli varsayım yapılır; sürüklenmesiz rastgele fiyatta sonuç ≈ 0R / komisyon kadar eksi çıkar.
- Kötü haber: hem SHORT teyit takibi (2 saat) hem dipten alım takibi (6 saat; en az %3 düşüş, BTC %1,5,
  ardından RSI dipten dönüş + MACD yukarı + yeşil mum). Hangisinin kazandırdığı `kural|haber|…` ve
  `kural|dip|…` anahtarlarıyla öğrenilir.
- Tasarruf modunda otomatik Claude incelemesi yok. Claude yalnız kullanıcı komutları, açık pozisyonla ilgili
  haber, haftalık ayar değerlendirmesi, en fazla günde bir kural defteri güncellemesi ve ucuz modelle
  tek tek işlem dersleri için kullanılır. Ücretsiz kural işlemleri Claude'a sorulmaz.

### Seçicilik ve stratejilerin ayrı ölçülmesi

- `giris_puani` (6-10): taramadan gelen adaylar için öğrenilen en düşük puan. Geçmiş veri denemesi daha
  seçici (+1, +2) ve daha az seçici (-1) ayarları dener; iki dönemde de anlamlı biçimde iyiyse benimser.
- Kısa vade denemesi artık canlıdaki bütün stratejileri içerir: anlık kural, pump'ta long, dump'ta short,
  plan çıkmayan sert hareketten sonra geri çekilmede giriş (3 saat) ve sert düşüş sonrası dipten alım
  (6 saat; haber yerine sert düşüşle denenir). Her strateji ayrı değerlendirilir; komisyon sonrası
  KANITLANMIŞ zarar ettiren strateji canlıda durdurulur (`backtest.strategy_ok`), her gün yeniden ölçülür.

### Sessiz öğrenme, geçmiş haberler, geriye bakış ve iz süren stop

- **İz süren stop** (`iz_atr`, orta vadede varsayılan 3 ATR): hedef 1'den sonra kalan yarı sabit hedef
  yerine fiyatı geriden izleyen stop'la taşınır (üst sınır 12R). Kullanıcıya yalnız kilitlenen kâr her +1R
  arttığında "stop'u şuraya çek" yazılır. Geçmiş veri denemesi aç/kapat/genişlet/daralt seçeneklerini dener.
- **Olay denemesi** (`olay`): en hareketli 30 coinde son 30 gün; yalnız pump/dump, geri çekilme ve dipten
  alım. Kısa vade sonuçlarıyla birleştirilerek strateji kararları verilir.
- **Geçmiş haberler** (`learn_news`): botun kaydettiği haberlerden yönü belli olanlar için canlıdaki
  "haber + teyit" ve "dipten alım" kuralları gerçek fiyatlarda oynatılır.
- **Geriye bakış** (`replay.py`): kapanan/iptal olan gerçek sinyaller geniş stop, dar stop, iz süren stop ve
  "hemen gir" seçenekleriyle yeniden oynatılır; fark en az 15 sinyalde şans dışıysa ders olarak kaydedilir.
- **Sessizlik**: günlük deneme kullanıcıya yalnız bir şey değiştiğinde (ayar, saat kısıtı, strateji durdurma/
  açma, kanıtlanma) kısa mesaj atar; tam özet `/gecmis` ile görülür.

## Pump/dump sağlamlık testi
Olay denemesinde pump/dump sonucu "şişmiş mi" diye üç şekilde zorlanır (ücretsiz, /gecmis içinde):
1. Daha kötü dolum: işlem başına %0.3 ve %0.6 ek kayma (hızlı harekette gerçek dolum).
2. Son 3 gün hariç: coinler bugünkü 24 saatlik oynaklığa göre seçildiği için en çok son günler şişer.
3. Başka coinler: oynaklığa göre değil hacme göre seçilmiş 20 coin (seçim etkisi yok), +%0.3 kayma ile.
%0.3 kaymada ve başka coinlerde de "iyi" kalırsa "sağlam", artı görünüp zorlaştırınca kanıtı kaybolursa
"şişmiş olabilir" denir. Durum değişince (gecmis_saglam_<tur>) kullanıcıya tek satır bildirilir.
Etiketler (yalnız artı görünen strateji): evet (hepsi ✅) · muhtemelen (ters kanıt yok, bazı testlerde veri az)
· son_gunler (son 3 gün çıkınca ortalama yarıdan fazla düşüyor) · hayir (kötü dolumda kanıt kayboluyor ya da
başka coinlerde yeterli veriyle eksi). Az veri ceza sayılmaz.

## Hız, fonlama ve listeleme avı (ücretsiz)
- **Hız:** pump avcısı 20 sn'de bir (tek istek) bakar; 5 dk %4 / 15 dk %7'ye ek olarak 1 dk %2,5 hareketi de
  yakalar (ANALIST_PUMP_1DK). Erken yakalama = daha iyi dolum (sağlamlık testi kaymanın R'yi erittiğini gösterdi).
  Not: geçmiş veri denemesi 5 dk mumla yapıldığı için 1 dk tetiği orada sınanamaz; canlı sonuçlardan öğrenilir.
- **Fonlama:** pump/dump, geri çekilme, haber ve listeleme planlarında vadeli fonlama oranına bakılır
  (5 dk önbellek). Plan yönündeki taraf aşırı kalabalıksa (|fonlama| ≥ %0,05 / 8 saat, ANALIST_FONLAMA_MAX)
  plan verilmez; karşı taraf kalabalıksa gerekçeye "likidasyonlar hızlandırabilir" notu eklenir. Sinyale
  `fonlama` kaydedilir. Geçmiş veride (olay denemesi) her pump/dump işlemi o andaki fonlamaya göre ayrılır:
  kalabalık tarafa girmek anlamlı kötüyse filtre doğrulanır, anlamlı iyiyse filtre kapanır (fonlama_filtresi).
- **Listeleme:** Binance duyuru sayfası (katalog 48) dakikada bir okunur (listing.py). Yeni "Will List" /
  "Futures Will Launch" duyurusu hemen bildirilir. Coin spotta zaten varsa 2 saat izlenir (tur "listeleme"):
  fiyat yükselir ve grafik teyit ederse LONG. Yoksa yalnız bilgi. Geçmiş 60 günün duyurularıyla aynı kural
  denenir (learn_listings); zarar ettirdiği kanıtlanırsa durdurulur.

## Sabit %1 stop / %3 hedef denemesi (kullanıcı isteği, sonra çıkarılabilir)
`sabit_stop_pct` / `sabit_hedef_pct` (0 = kapalı). Açıkken plan_from stop'u girişten tam %1, hedefi tam %3 koyar;
hedef 1 = hedef 2 olduğu için tamamı %3'te kapanır, iz süren stop kullanılmaz. Başa baş ≈ %28 kazanma (komisyonla).
Geçmiş veri denemesi her vadede ve pump/dump'ta (%0,3 kayma ile) bunu şimdiki ayarla yan yana gösterir
(fixed_test). Ayrıca ayar varyantıdır: iki ayrı dönemde de anlamlı daha iyiyse bot kendisi geçer; kötüleşirse kapatır.
Kaldırmak için: VARIANTS'tan ("sabit", ...) satırları ve fixed_test çağrıları silinir.
**Gölge deneme (canlı):** geriye bakış (replay.py) her kapanan gerçek sinyali bir de "sabit %1 stop / %3 hedef"
ile oynatır (sabit_1_3). Daha önce oynatılmış sinyaller de bir kez yeniden oynatılır. Özet hem bütün sinyaller
hem yalnız pump'ta long sinyalleri için ayrı satır verir (gerçekte ort. R / sabitle ort. R). En az 15 sinyalde
şans payı dışında fark çıkarsa bir kez bildirilir. Davranışı değiştirmez; karar kullanıcıyla birlikte verilir.
**A/B cüzdanları (/sanal, canlı):** her yeni sinyal kaydedilirken (add_signal) aynı giriş bölgesiyle bir ikiz
açılır (tablo `golge`): stop girişten %1, tamamı %3'te kapanır. İkizler takipçide (tracker.check_shadows) sessizce
ilerler, mesaj atmaz, istatistiklere/öğrenmeye karışmaz. /sanal'da iki ayrı 100$ cüzdan: 🅰️ botun kendi stop/hedefi,
🅱️ %1/%3; ikisinde de her işleme kasanın %50'si sinyalin kaldıracıyla girer (ANALIST_DENEME_TEMINAT), yalnız
ikizi olan sinyaller sayılır; ayrıca yalnız pump & dump satırı.
Açılışta ve /sanal'da ikizi olmayan açık sinyallere ikiz eklenir (tracker.backfill_shadows); zaten girilmiş
olanda ikiz aynı giriş fiyatından başlar ve girişten bu yana mumlar oynatılır. /sanal sade: her kasa tek satır.

## Trend takibi ve funding arbitrajı (ücretsiz)
- **Trend takibi (trend.py):** 10 büyük coin (BTC, ETH, SOL, BNB, XRP, DOGE, ADA, AVAX, LINK, LTC), 4 saatlik.
  Giriş: mum son 55 mumun en yükseğinin üstünde kapanır (yeni kırılım) ve fiyat günlük EMA200 üstünde → LONG
  (tersi SHORT). Stop 3 ATR; sabit hedef yok: `iz_bastan=1` ile stop girişten itibaren 3 ATR geriden gelir
  (tracker). En fazla 60 gün, en fazla 2x. 4 saatlik mum kapandıktan 3 dk sonra taranır (trend_job).
  Geçmiş veride ~3 yıl denenir (kurulum kural|trend|..., karar gecmis_strateji_trend); kanıtlanmış zararda durur.
- **Funding arbitrajı (funding.py):** sanal cüzdan (100$). En likit 20 coinde fonlaması en yüksek olan ≥ %0,02/8s
  ise spot al + aynı miktar vadeli short (pozisyon = cüzdanın yarısı); fonlama eksiye dönünce çık. Masraf %0,3.
  Saatte bir güncellenir (funding_job), yalnız açılış/kapanışta mesaj. Son 180 günün gerçek fonlama ödemeleriyle
  aynı kural denenir (rotate); zararlıysa yeni pozisyon açılmaz. Baz farkı ve borsa riski hesaba katılmadı.
- Grid bot ve market making/HFT kurulmadı: grid sert trendde ciddi zarar eder, HFT fonlarla yarışamaz.
