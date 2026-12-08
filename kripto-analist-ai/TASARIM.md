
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
