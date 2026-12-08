"""Koruma kuralları: otomatik sinyal vermeden önce son kontrol (ücretsiz).

1. Kayıp freni: art arda 3 işlem zararla kapandıysa 12 saat yeni otomatik sinyal yok (psikoloji kitaplarının
   ortak dersi: seri kayıptan sonra karar kalitesi düşer). Mola süresince bot kendini geçmiş veride yeniden dener.
2. BTC filtresi: BTC son 1 saatte sert düştüyse altcoin LONG'u, sert yükseldiyse SHORT'u verilmez.
   Eşik öğrenilen bir ayardır (rule_params.btc_filtre_pct); geçmiş veride işe yarayıp yaramadığı ölçülür.
3. Saat filtresi: geçmiş veride BELLİ saatlerde ANLAMLI biçimde zarar edildiği kanıtlanmışsa o saatlerde
   sinyal verilmez (backtest.learn_hours). 1-2 kötü sonuç bunu tetiklemez.
"""
from __future__ import annotations

import json
import os
import time
from datetime import datetime, timedelta, timezone

from . import market_data, rule_params
from .knowledge import KnowledgeBase

LOSS_STREAK = int(os.getenv("ANALIST_FREN_SERI", "3"))
BRAKE_HOURS = float(os.getenv("ANALIST_FREN_SAAT", "12"))
NOTIFIED_KEY = "fren_bildirilen"

_btc: tuple[float, float | None] = (0.0, None)


def btc_change_1h() -> float | None:
    """BTC'nin son 1 saatlik % değişimi (3 dakika önbellekli)."""
    global _btc
    if time.time() - _btc[0] < 180:
        return _btc[1]
    try:
        df = market_data.ohlcv("BTC/USDT", "5m", limit=13)
        v = round((float(df["close"].iloc[-1]) / float(df["close"].iloc[0]) - 1) * 100, 2)
    except Exception:
        v = None
    _btc = (time.time(), v)
    return v


def brake(kb: KnowledgeBase, now: datetime | None = None) -> dict | None:
    """Fren aktifse {'bitis', 'son_id', 'seri'}; değilse None."""
    now = now or datetime.now(timezone.utc)
    rows = kb.db.execute(
        "SELECT id, r_katsayi, cikis_zamani FROM sinyaller WHERE durum='kapandi' AND r_katsayi IS NOT NULL "
        "ORDER BY cikis_zamani DESC, id DESC LIMIT ?", (LOSS_STREAK,)).fetchall()
    if len(rows) < LOSS_STREAK or any(r["r_katsayi"] >= 0 for r in rows):
        return None
    until = datetime.fromisoformat(rows[0]["cikis_zamani"]) + timedelta(hours=BRAKE_HOURS)
    if now >= until:
        return None
    return {"bitis": until, "son_id": rows[0]["id"], "seri": LOSS_STREAK}


def brake_news(kb: KnowledgeBase) -> str | None:
    """Fren yeni devreye girdiyse bir kez gönderilecek mesaj."""
    b = brake(kb)
    if not b or kb.setting(NOTIFIED_KEY) == str(b["son_id"]):
        return None
    kb.set_setting(NOTIFIED_KEY, str(b["son_id"]))
    until = (b["bitis"] + timedelta(hours=3)).strftime("%H:%M")
    return (f"🧯 KAYIP FRENİ: art arda {b['seri']} işlem zararla kapandı.\n"
            f"Saat {until}'e kadar yeni otomatik sinyal vermiyorum. Bu sürede kurallarımı geçmiş veride "
            "yeniden deneyip gözden geçiriyorum. Açık pozisyonları takip etmeye devam ediyorum.")


def blocked_hours(kb: KnowledgeBase) -> list[int]:
    try:
        return list(json.loads(kb.setting("saat_filtresi") or "{}").get("engelli", []))
    except ValueError:
        return []


def check(kb: KnowledgeBase, symbol: str, yon: str, now: datetime | None = None,
          btc_1h: float | None = None, use_btc: bool = True, mode: str = "kisa") -> str | None:
    """Otomatik sinyal verilmemesi için bir neden varsa onu (kısa Türkçe) döndürür; yoksa None.
    Saat ve BTC filtresi yalnız kısa vadede uygulanır (uzun işlemde 1 saatlik BTC hareketi belirleyici değil)."""
    now = now or datetime.now(timezone.utc)
    b = brake(kb, now)
    if b:
        return (f"kayıp freni açık (art arda {b['seri']} zarar), "
                f"{(b['bitis'] + timedelta(hours=3)).strftime('%H:%M')}'e kadar mola")
    if mode != "kisa":
        return None
    hour_tr = (now + timedelta(hours=3)).hour
    if hour_tr // 4 in blocked_hours(kb):
        a = (hour_tr // 4) * 4
        return (f"{a:02d}:00-{a + 4:02d}:00 arası geçmiş veride anlamlı biçimde zarar ettirdi, "
                "bu saatte işlem vermiyorum")
    if use_btc and not symbol.startswith("BTC/"):
        chg = btc_change_1h() if btc_1h is None else btc_1h
        thr = rule_params.load(kb)["btc_filtre_pct"]
        if chg is not None and yon == "long" and chg <= -thr:
            return f"BTC son 1 saatte %{chg:+.1f} düştü; BTC düşerken altcoin long'u genelde kaybettirir"
        if chg is not None and yon == "short" and chg >= thr:
            return f"BTC son 1 saatte %{chg:+.1f} yükseldi; BTC yükselirken altcoin short'u riskli"
    return None
