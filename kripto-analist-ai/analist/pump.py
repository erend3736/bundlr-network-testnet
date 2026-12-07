"""Pump/dump avcısı: bütün USDT paritelerinin fiyatını dakikada bir (tek istekle) alır,
birkaç dakikada sert hareket eden coinleri yakalar. LLM kullanmaz, ücretsizdir."""
from __future__ import annotations

import os
import time
from collections import deque

from . import market_data, scanner

PUMP_5M = float(os.getenv("ANALIST_PUMP_5DK", "4"))     # 5 dakikada en az % hareket
PUMP_15M = float(os.getenv("ANALIST_PUMP_15DK", "7"))   # 15 dakikada en az % hareket
MIN_VOLUME = float(os.getenv("ANALIST_PUMP_MIN_HACIM", "3000000"))  # 24s USDT hacmi
ALERT_COOLDOWN = 2 * 3600  # aynı coin için en fazla 2 saatte bir uyarı

_history: dict[str, deque] = {}
_alerted: dict[str, float] = {}


def _change(hist: deque, now: float, seconds: int) -> float | None:
    """hist içinde 'seconds' önceki (ya da en yakın daha eski) fiyata göre % değişim."""
    past = None
    for t, p in hist:
        if now - t >= seconds:
            past = p
        else:
            break
    if past is None:
        return None
    return (hist[-1][1] / past - 1) * 100


def detect(prices: dict[str, tuple[float, float]], now: float | None = None) -> list[dict]:
    """prices: sembol -> (son fiyat, 24s USDT hacmi). Sert hareket edenleri döndürür."""
    now = now or time.time()
    out = []
    for sym, (last, qv) in prices.items():
        h = _history.setdefault(sym, deque())
        h.append((now, last))
        while h and now - h[0][0] > 20 * 60:
            h.popleft()
        if qv < MIN_VOLUME or now - _alerted.get(sym, 0) < ALERT_COOLDOWN:
            continue
        c5, c15 = _change(h, now, 5 * 60), _change(h, now, 15 * 60)
        hit = (c5 is not None and abs(c5) >= PUMP_5M) or (c15 is not None and abs(c15) >= PUMP_15M)
        if hit:
            _alerted[sym] = now
            main = c15 if c15 is not None and abs(c15) >= abs(c5 or 0) else c5
            out.append({"sembol": sym, "degisim_5dk": round(c5 or 0, 2), "degisim_15dk": round(c15 or 0, 2),
                        "tur": "pump" if main > 0 else "dump", "fiyat": last, "hacim_24s": qv})
    out.sort(key=lambda r: -max(abs(r["degisim_5dk"]), abs(r["degisim_15dk"])))
    return out


def poll() -> list[dict]:
    """Borsadan tek istekle bütün fiyatları alıp detect() çalıştırır."""
    ex = market_data._exchange(market_data.config.EXCHANGE)
    prices = {}
    for sym, t in ex.fetch_tickers().items():
        m = ex.markets.get(sym)
        if not m or not m.get("spot") or m.get("quote") != "USDT":
            continue
        base = m.get("base", "")
        if base in scanner.STABLE or base in scanner.EXCLUDE or base.endswith(scanner.LEVERAGED):
            continue
        if t.get("last"):
            prices[sym] = (float(t["last"]), float(t.get("quoteVolume") or 0))
    return detect(prices)
