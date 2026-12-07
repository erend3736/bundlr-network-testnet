"""Ayarlar. Ortam değişkenleriyle değiştirilebilir."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MODEL = os.getenv("ANALIST_MODEL", "claude-opus-5-5")
# Kitap okuma (çok parça, yüksek hacim) için ucuz model; analiz ve al-sat kararları MODEL ile yapılır.
BOOK_MODEL = os.getenv("ANALIST_KITAP_MODEL", "claude-haiku-5-5")
DB_PATH = Path(os.getenv("ANALIST_DB", ROOT / "veri" / "bilgi.db"))
LIBRARY_DIR = Path(os.getenv("ANALIST_KUTUPHANE", ROOT / "kutuphane"))
REPORTS_DIR = Path(os.getenv("ANALIST_RAPORLAR", ROOT / "raporlar"))
EXCHANGE = os.getenv("ANALIST_BORSA", "binance")

# Varsayılan izleme listesi ve zaman dilimleri
WATCHLIST = os.getenv("ANALIST_IZLEME", "BTC/USDT,ETH/USDT,SOL/USDT").split(",")
TIMEFRAMES = ["1d", "4h", "1h"]

# Haber kaynakları (RSS). Değer tek adres ya da sırayla denenecek adres listesi olabilir.
# Biri çalışmazsa diğerleri etkilenmez; durum /kaynaklar ile görülür.
NEWS_FEEDS = {
    # Toplayıcılar: binlerce siteden en yeni haberler
    "Google News (crypto)": "https://news.google.com/rss/search?q=bitcoin+OR+crypto+OR+ethereum+when:1d&hl=en-US&gl=US&ceid=US:en",
    "Google News (markets)": "https://news.google.com/rss/search?q=fed+OR+inflation+OR+stocks+when:1d&hl=en-US&gl=US&ceid=US:en",
    "Google Haberler (kripto)": "https://news.google.com/rss/search?q=kripto+OR+bitcoin+when:1d&hl=tr&gl=TR&ceid=TR:tr",
    # Global kripto
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "The Block": "https://www.theblock.co/rss.xml",
    "Decrypt": "https://decrypt.co/feed",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/.rss/full/",
    "CryptoSlate": "https://cryptoslate.com/feed/",
    "Blockworks": ["https://blockworks.co/feed/", "https://blockworks.co/feed",
                   "https://news.google.com/rss/search?q=site:blockworks.co+when:2d&hl=en-US&gl=US&ceid=US:en"],
    "DL News": "https://www.dlnews.com/arc/outboundfeeds/rss/",
    "The Defiant": "https://thedefiant.io/api/feed",
    "BeInCrypto": "https://beincrypto.com/feed/",
    "CryptoPotato": "https://cryptopotato.com/feed/",
    "U.Today": "https://u.today/rss",
    "Bitcoinist": "https://bitcoinist.com/feed/",
    "NewsBTC": "https://www.newsbtc.com/feed/",
    "CoinGape": "https://coingape.com/feed/",
    # Ekonomi, makro, düzenleyiciler
    "CNBC Markets": ["https://www.cnbc.com/id/10000664/device/rss/rss.html",
                     "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=10000664"],
    "MarketWatch": "https://feeds.content.dowjones.io/public/rss/mw_topstories",
    "Yahoo Finance": ["https://feeds.finance.yahoo.com/rss/2.0/headline?s=BTC-USD,ETH-USD,%5EGSPC&region=US&lang=en-US",
                      "https://finance.yahoo.com/news/rssindex"],
    "Investing.com": "https://www.investing.com/rss/news_301.rss",
    "Federal Reserve": "https://www.federalreserve.gov/feeds/press_all.xml",
    "SEC": "https://www.sec.gov/news/pressreleases.rss",
    # Türkçe
    "Cointelegraph TR": ["https://tr.cointelegraph.com/rss", "https://tr.cointelegraph.com/feed",
                         "https://news.google.com/rss/search?q=site:tr.cointelegraph.com+when:2d&hl=tr&gl=TR&ceid=TR:tr"],
    "BeInCrypto TR": "https://tr.beincrypto.com/feed/",
    "Koin Bülteni": "https://koinbulteni.com/feed",
    "Coin Mühendisi": ["https://coinmuhendisi.com/feed/", "https://coinmuhendisi.com/feed/rss/",
                       "https://news.google.com/rss/search?q=site:coinmuhendisi.com+when:2d&hl=tr&gl=TR&ceid=TR:tr"],
    "Uzmancoin": "https://uzmancoin.com/feed/",
    "Bloomberg HT": "https://www.bloomberght.com/rss",
    "Investing TR": "https://tr.investing.com/rss/news_301.rss",
}
# Ek kaynak eklemek için: ANALIST_EK_KAYNAK="Ad|https://site/feed,Ad2|https://..."
for _item in filter(None, os.getenv("ANALIST_EK_KAYNAK", "").split(",")):
    if "|" in _item:
        _n, _u = _item.split("|", 1)
        NEWS_FEEDS[_n.strip()] = _u.strip()

# Son dakika haber kontrolü aralığı (dakika) ve bildirim eşiği
NEWS_MINUTES = max(5, int(os.getenv("ANALIST_HABER_DAKIKA", "10")))
ALERT_THRESHOLD = float(os.getenv("ANALIST_SON_DAKIKA_ESIK", "3"))

# Sinyal takibinde fiyat kontrol aralığı (saniye)
TRACK_SECONDS = max(5, int(os.getenv("ANALIST_TAKIP_SANIYE", "15")))

# Bir playbook kuralının "kanıtlanmış" sayılması için gereken en az tahmin sayısı
MIN_EVIDENCE = 5

# Refusal (güvenlik reddi) durumunda sunucu tarafı yedek model
FALLBACK_BETA = "server-side-fallback-2026-07-01"
