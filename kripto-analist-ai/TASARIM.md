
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
