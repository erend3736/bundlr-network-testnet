"""RSS haber toplayıcı. Ajan ayrıca analiz sırasında web araması yapar."""
from __future__ import annotations

import re

from . import config
from .knowledge import KnowledgeBase


def _clean(html: str, n: int = 600) -> str:
    text = re.sub(r"<[^>]+>", " ", html or "")
    return re.sub(r"\s+", " ", text).strip()[:n]


def collect(kb: KnowledgeBase, feeds: dict[str, str] = config.NEWS_FEEDS) -> int:
    import feedparser

    new = 0
    for name, url in feeds.items():
        try:
            parsed = feedparser.parse(url)
        except Exception as exc:  # bir kaynağın hatası diğerlerini durdurmasın
            print(f"[haber] {name}: {exc}")
            continue
        for e in parsed.entries[:40]:
            link = e.get("link")
            if not link:
                continue
            new += kb.add_news(
                url=link,
                kaynak=name,
                baslik=_clean(e.get("title", ""), 300),
                ozet=_clean(e.get("summary", "")),
                yayin=e.get("published", ""),
            )
    return new
