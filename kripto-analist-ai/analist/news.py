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

UA = "Mozilla/5.0 (compatible; KriptoAnalistAI/1.0; +rss reader)"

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

    name, url = item
    try:
        parsed = feedparser.parse(url, agent=UA, request_headers={"Accept-Language": "en,tr"})
        if parsed.get("bozo") and not parsed.entries:
            raise RuntimeError(str(parsed.get("bozo_exception", "okunamadı"))[:120])
        return name, parsed.entries[:25], None
    except Exception as exc:
        return name, [], str(exc)[:120]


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
