"""Ayarlar. Ortam değişkenleriyle değiştirilebilir."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

MODEL = os.getenv("ANALIST_MODEL", "claude-opus-5-5")
DB_PATH = Path(os.getenv("ANALIST_DB", ROOT / "veri" / "bilgi.db"))
LIBRARY_DIR = Path(os.getenv("ANALIST_KUTUPHANE", ROOT / "kutuphane"))
REPORTS_DIR = Path(os.getenv("ANALIST_RAPORLAR", ROOT / "raporlar"))
EXCHANGE = os.getenv("ANALIST_BORSA", "binance")

# Varsayılan izleme listesi ve zaman dilimleri
WATCHLIST = os.getenv("ANALIST_IZLEME", "BTC/USDT,ETH/USDT,SOL/USDT").split(",")
TIMEFRAMES = ["1d", "4h", "1h"]

# Haber kaynakları (RSS)
NEWS_FEEDS = {
    "CoinDesk": "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "Cointelegraph": "https://cointelegraph.com/rss",
    "The Block": "https://www.theblock.co/rss.xml",
    "Decrypt": "https://decrypt.co/feed",
    "Bitcoin Magazine": "https://bitcoinmagazine.com/.rss/full/",
}

# Sinyal takibinde fiyat kontrol aralığı (saniye)
TRACK_SECONDS = max(5, int(os.getenv("ANALIST_TAKIP_SANIYE", "15")))

# Bir playbook kuralının "kanıtlanmış" sayılması için gereken en az tahmin sayısı
MIN_EVIDENCE = 5

# Refusal (güvenlik reddi) durumunda sunucu tarafı yedek model
FALLBACK_BETA = "server-side-fallback-2026-07-01"
