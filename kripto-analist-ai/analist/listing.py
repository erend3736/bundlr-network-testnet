"""Binance listeleme duyurusu avcısı (ücretsiz, LLM yok).

Binance'in duyuru sayfasını dakikada bir okur. Yeni listeleme duyurusu çıkınca:
- Hemen haber verir (en büyük pumplar çoğu zaman bu duyurularla başlar).
- Coin Binance spotta zaten işlem görüyorsa (ör. vadeli kontrat açılışı duyurusu) 2 saat izler:
  fiyat yükselir VE grafik teyit ederse LONG planı verir (haber tek başına yetmez, zirve kovalanmaz).
- Coin Binance'te henüz yoksa yalnız bilgi verir: açılış anı aşırı oynaktır, kovalanmaz.
Sonuçlar ayrı kurulum anahtarıyla (kural|listeleme|...) kaydedilir; işe yarayıp yaramadığını bot
kendi sonuçlarından ve geçmiş duyurularla yaptığı denemeden (backtest.learn_listings) öğrenir.
"""
from __future__ import annotations

import json
import logging
import re
import urllib.request

from .knowledge import KnowledgeBase

log = logging.getLogger(__name__)

URL = ("https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
       "?type=1&catalogId=48&pageNo={page}&pageSize={size}")   # 48 = Yeni kripto listelemeleri
SEEN_KEY = "listeleme_gorulen"
UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Safari/605.1.15"

_SPOT = re.compile(r"\bwill list\b", re.I)
_FUT = re.compile(r"\bfutures will launch\b", re.I)
_SKIP = re.compile(r"\bdelist|\balpha\b|\bpre-?market\b", re.I)
_PAREN = re.compile(r"\(([A-Z0-9]{2,15})\)")
_PERP = re.compile(r"\b(?:1000|1M)?([A-Z0-9]{2,15}?)USDT\b")


def parse(title: str) -> tuple[str | None, list[str]]:
    """Duyuru başlığından (tür, coinler). tür: 'spot' | 'vadeli' | None (listeleme değil)."""
    if _SPOT.search(title) and not re.search(r"\bdelist", title, re.I):
        return "spot", list(dict.fromkeys(_PAREN.findall(title)))
    if _FUT.search(title) and not _SKIP.search(title):
        return "vadeli", list(dict.fromkeys(_PERP.findall(title)))
    return None, []


def fetch(page: int = 1, size: int = 20) -> list[dict]:
    """[{kod, baslik, zaman_ms}] — en yeni önce."""
    req = urllib.request.Request(URL.format(page=page, size=size), headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as r:
        data = json.loads(r.read().decode())
    out = []

    def walk(x):
        if isinstance(x, dict):
            if "title" in x and ("code" in x or "id" in x):
                out.append({"kod": str(x.get("code") or x.get("id")), "baslik": x["title"],
                            "zaman_ms": int(x.get("releaseDate") or 0)})
                return
            for v in x.values():
                walk(v)
        elif isinstance(x, list):
            for v in x:
                walk(v)
    walk(data)
    return out


def new_announcements(kb: KnowledgeBase, items: list[dict] | None = None) -> list[dict]:
    """Daha önce görülmemiş listeleme duyuruları. İlk çalışmada eskileri sessizce 'görüldü' sayar."""
    items = fetch() if items is None else items
    raw = kb.setting(SEEN_KEY)
    seen = set(json.loads(raw)) if raw else None
    fresh = []
    for it in items:
        if seen is not None and it["kod"] not in seen:
            kind, coins = parse(it["baslik"])
            if kind and coins:
                fresh.append(it | {"tur": kind, "coinler": coins})
    keep = list(dict.fromkeys([it["kod"] for it in items] + list(seen or [])))[:300]
    kb.set_setting(SEEN_KEY, json.dumps(keep))
    return fresh


def history(pages: int = 3, size: int = 50) -> list[dict]:
    """Geçmiş listeleme duyuruları (geçmiş veride deneme için)."""
    out = []
    for p in range(1, pages + 1):
        try:
            got = fetch(p, size)
        except Exception as exc:
            log.warning("listeleme geçmişi alınamadı (sayfa %s): %s", p, exc)
            break
        if not got:
            break
        for it in got:
            kind, coins = parse(it["baslik"])
            if kind and coins and it["zaman_ms"]:
                out.append(it | {"tur": kind, "coinler": coins})
    return out
