"""Haber toplayıcı (RSS, paralel) ve son dakika önem puanlaması.

Önem puanı kural tabanlıdır (ücretsiz): piyasayı sarsabilecek anahtar kelimeler puan getirir.
Eşiği geçen yeni haberler Telegram'a "son dakika" olarak gönderilir.
"""
from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from . import config
from .knowledge import KnowledgeBase

# Bazı siteler bot görünümlü istekleri engelliyor; standart tarayıcı kimliği kullan.
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 "
      "(KHTML, like Gecko) Version/17.5 Safari/605.1.15")

# (desen, puan) — İngilizce ve Türkçe
KEYWORDS = [
    (r"\b(hack(ed|lendi)?|exploit|drain(ed)?|stolen|çalındı|saldırı)\b", 3),
    (r"\b(sec|cftc|doj|spk|bddk|masak)\b", 1.5),
    (r"\b(etf)\b", 1.5),
    (r"\b(approv(e|ed|al)|onay(land[ıi]|ı)?|reject(ed)?|ret|reddetti)\b", 1.5),
    (r"\b(ban(s|ned)?|yasak(land[ıi])?|crackdown)\b", 2.5),
    (r"\b(lawsuit|sued|charges?|indictment|dava|suçlama|tutukland[ıi])\b", 2),
    (r"\b(bankrupt(cy)?|insolven(t|cy)|iflas|halt(s|ed)? withdrawals|çekimleri durdur)\b", 3),
    (r"\b(fed|fomc|powell|ecb|tcmb|merkez bankası|cpi|enflasyon|inflation|nonfarm|tarım dışı)\b", 1.5),
    (r"\b(rate (cut|hike|decision)|interest rates?|faiz (indirimi|artırımı|kararı))\b", 2),
    (r"\b(depeg|de-peg|liquidat(ion|ed)s?|tasfiye|likidasyon)\b", 2),
    (r"\b(list(s|ing|ed)|delist(s|ing|ed)?|listele(di|me|niyor)|listeden)\b", 1),
    (r"\b(binance|coinbase|blackrock|tether|usdt|circle|microstrategy|strategy)\b", 0.5),
    (r"\b(all[- ]time high|ath|rekor|crash(es|ed)?|çöküş|plunge[sd]?|soar(s|ed)?|surge[sd]?|sert düşüş|sert yükseliş)\b", 1.5),
    (r"\b(breaking|son dakika|flaş|urgent|acil)\b", 1.5),
]
KEYWORDS = [(re.compile(p, re.I), w) for p, w in KEYWORDS]

# Son toplama turunda her kaynağın durumu: ad -> (ok, mesaj, zaman)
feed_status: dict[str, tuple[bool, str, str]] = {}


def _clean(html: str, n: int = 600) -> str:
    text = re.sub(r"<[^>]+>", " ", html or "")
    return re.sub(r"\s+", " ", text).strip()[:n]


def importance(title: str, summary: str = "") -> float:
    text = f"{title} {title} {summary}"  # başlık iki kat ağırlıklı
    return round(sum(w for rx, w in KEYWORDS if rx.search(text)), 1)


def _fetch(item):
    import feedparser

    name, urls = item
    urls = [urls] if isinstance(urls, str) else list(urls)
    err = "okunamadı"
    for url in urls:  # sırayla dene, ilk çalışanı kullan
        try:
            parsed = feedparser.parse(url, agent=UA, request_headers={
                "Accept": "application/rss+xml, application/xml;q=0.9, */*;q=0.8",
                "Accept-Language": "en,tr;q=0.9"})
            if parsed.entries:
                return name, parsed.entries[:25], None
            err = str(parsed.get("bozo_exception", "boş yanıt"))[:120]
        except Exception as exc:
            err = str(exc)[:120]
    return name, [], err


def collect(kb: KnowledgeBase, feeds: dict[str, str] | None = None) -> list[dict]:
    """Tüm kaynakları paralel çeker; yeni eklenen haberleri (önem puanıyla) döndürür."""
    feeds = feeds or config.NEWS_FEEDS
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    new: list[dict] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        for name, entries, err in pool.map(_fetch, feeds.items()):
            feed_status[name] = (err is None and bool(entries), err or f"{len(entries)} haber", now)
            for e in entries:
                link = e.get("link")
                if not link:
                    continue
                title, summary = _clean(e.get("title", ""), 300), _clean(e.get("summary", ""))
                if kb.add_news(url=link, kaynak=name, baslik=title, ozet=summary, yayin=e.get("published", "")):
                    new.append({"kaynak": name, "baslik": title, "url": link, "onem": importance(title, summary)})
    return new


def breaking(new_items: list[dict], threshold: float | None = None) -> list[dict]:
    """Eşiği geçen haberleri, aynı başlık tekrarlarını eleyerek önem sırasıyla döndürür."""
    threshold = config.ALERT_THRESHOLD if threshold is None else threshold
    seen, out = set(), []
    for it in sorted(new_items, key=lambda x: x["onem"], reverse=True):
        key = re.sub(r"\W+", "", it["baslik"].lower())[:60]
        if it["onem"] >= threshold and key not in seen:
            seen.add(key)
            out.append(it)
    return out[:5]


# Başlıkta geçen coinleri bulmak için: isim -> sembol tabanı
COIN_NAMES = {
    "bitcoin": "BTC", "btc": "BTC", "ethereum": "ETH", "ether": "ETH", "solana": "SOL", "ripple": "XRP",
    "xrp": "XRP", "cardano": "ADA", "dogecoin": "DOGE", "doge": "DOGE", "binance coin": "BNB", "bnb": "BNB",
    "avalanche": "AVAX", "polkadot": "DOT", "chainlink": "LINK", "polygon": "POL", "litecoin": "LTC",
    "tron": "TRX", "toncoin": "TON", "shiba": "SHIB", "pepe": "PEPE", "sui": "SUI", "aptos": "APT",
    "arbitrum": "ARB", "optimism": "OP", "near protocol": "NEAR", "cosmos": "ATOM", "uniswap": "UNI",
    "stellar": "XLM", "hedera": "HBAR", "filecoin": "FIL", "injective": "INJ", "render": "RENDER",
    "worldcoin": "WLD", "celestia": "TIA", "ethena": "ENA", "aave": "AAVE", "bonk": "BONK", "floki": "FLOKI",
    "dogwifhat": "WIF", "pendle": "PENDLE", "jupiter": "JUP", "sei": "SEI", "kaspa": "KAS", "algorand": "ALGO",
}
# Büyük harfle yazılmış ama coin olmayan kısaltmalar
NOT_COINS = {"THE", "AND", "FOR", "NEW", "CEO", "SEC", "ETF", "USA", "USD", "GDP", "CPI", "FED", "IMF", "API",
             "NFT", "DEX", "CEX", "TVL", "ATH", "AI", "UK", "EU", "US", "IPO", "FBI", "DOJ", "CFTC", "BIS", "ECB",
             "ONE", "NOT", "ALL", "NOW", "TOP", "BIG", "WIN", "GAS", "MOVE", "HOT", "LOW", "KEY", "PAY", "BTC2"}


def coins_in(text: str, bases: set[str]) -> set[str]:
    """Metinde geçen coin tabanlarını (BTC, SOL...) bulur. bases: borsada işlem gören tabanlar."""
    found = set()
    low = text.lower()
    for name, base in COIN_NAMES.items():
        if re.search(rf"\b{re.escape(name)}\b", low) and base in bases:
            found.add(base)
    for tok in re.findall(r"\b[A-Z0-9]{3,10}\b", text):  # yalnız BÜYÜK harfli kısaltmalar (SOL, PEPE)
        if tok in bases and tok not in NOT_COINS:
            found.add(tok)
    return found


# ---------------- Haberin yönü (ücretsiz, kelime tabanlı) ----------------
# Kesin bilgi değil, olasılık: haberin fiyatı hangi yöne itmesinin DAHA OLASI olduğu. İşlem ancak grafik de
# aynı yönü teyit ederse açılır (watch.py).
NEGATIVE = [r"\bhack(ed|er|s)?\b", r"exploit", r"drain(ed)?", r"stolen", r"delist", r"lawsuit", r"\bsues?\b",
            r"charged", r"fraud", r"bankrupt", r"insolven", r"outage", r"halt(s|ed)? (withdraw|trading)",
            r"rate hike", r"hawkish", r"ban(s|ned)?\b", r"crackdown", r"investigat", r"unlock", r"liquidat",
            r"sell[- ]?off", r"plunge", r"crash", r"rug ?pull", r"vulnerab", r"\bdump(s|ed)?\b",
            r"sızıntı", r"hackl", r"çöktü", r"yasak", r"dava", r"faiz artır"]
POSITIVE = [r"\b(will )?list(s|ed|ing)?\b", r"approv", r"partnership", r"integrat", r"launch(es|ed)?",
            r"rate cut", r"dovish", r"inflow", r"adopt", r"etf (approval|inflow)", r"buyback", r"burn",
            r"surge", r"rall(y|ies)", r"record high", r"all[- ]time high", r"upgrade", r"mainnet",
            r"onay", r"listel", r"ortaklık", r"faiz indir"]
MACRO = [r"\bfed\b", r"fomc", r"interest rate", r"\bcpi\b", r"inflation", r"powell", r"faiz", r"enflasyon",
         r"tariff", r"recession"]
_NEG = [re.compile(p, re.I) for p in NEGATIVE]
_POS = [re.compile(p, re.I) for p in POSITIVE]
_MAC = [re.compile(p, re.I) for p in MACRO]


def sentiment(title: str) -> tuple[str | None, bool]:
    """('kotu'|'iyi'|None, makro_mu). İkisi birden ya da hiçbiri eşleşirse None (belirsiz: işlem yok)."""
    neg = sum(bool(rx.search(title)) for rx in _NEG)
    pos = sum(bool(rx.search(title)) for rx in _POS)
    macro = any(rx.search(title) for rx in _MAC)
    if neg and not pos:
        return "kotu", macro
    if pos and not neg:
        return "iyi", macro
    return None, macro
