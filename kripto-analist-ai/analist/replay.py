"""Geriye bakış (ücretsiz, sessiz): botun GERÇEK sinyallerini kapandıktan sonra farklı ayarlarla yeniden oynatır.

"Stop daha genişte olsaydı? Daha darda? Kalan yarı iz süren stop'la taşınsaydı? Bölgeyi beklemeden hemen
girilseydi?" Her sinyal için seçeneğin R'si ile gerçekte olan R'nin farkı kaydedilir. Bir seçenek ancak
yeterli sinyalde (en az 15) ve şans payı dışında daha iyi/kötü çıkarsa ders sayılır (stats.verdict).
Girilmeden iptal olan sinyaller de dahildir: "hemen girseydim ne olurdu?" sorusu en çok onlar için anlamlı.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import pandas as pd

from . import market_data, stats, tracker
from .knowledge import KnowledgeBase

log = logging.getLogger("analist.replay")

FEE_PCT = 0.1
MIN_N = 15
SUMMARY_KEY = "geriye_bakis_ozet"
ALTS = {
    "genis_stop": "stop 1,5 kat genişte olsaydı",
    "dar_stop": "stop 0,75 kat darda olsaydı",
    "iz_stop": "kalan yarı iz süren stop'la taşınsaydı",
    "hemen_gir": "bölgeyi beklemeden hemen girilseydi",
}


def _tf(s: dict) -> str:
    hours = (datetime.fromisoformat(s["bitis"]) - datetime.fromisoformat(s["olusturma"])).total_seconds() / 3600
    return "5m" if hours <= 16 else "1h" if hours <= 400 else "1d"


def _variant(s: dict, alt: str | None) -> dict:
    v = {k: s[k] for k in ("yon", "giris_alt", "giris_ust", "stop", "hedef1", "hedef2", "bitis")}
    v |= {"id": s["id"], "durum": "bekliyor", "tp1_vuruldu": 0, "iz_mesafe": s.get("iz_mesafe")}
    mid = (v["giris_alt"] + v["giris_ust"]) / 2
    risk = abs(mid - v["stop"])
    sign = -1 if v["yon"] == "short" else 1
    if alt == "genis_stop":
        v["stop"] = mid - sign * risk * 1.5
    elif alt == "dar_stop":
        v["stop"] = mid - sign * risk * 0.75
    elif alt == "iz_stop":
        v["iz_mesafe"] = risk
        v["hedef2"] = mid + sign * 12 * risk
    elif alt == "hemen_gir":
        v["giris_alt"] = v["giris_ust"] = s["olusturma_fiyati"]
    v["stop_guncel"] = v["stop"]
    return v


def _play(v: dict, df: pd.DataFrame, step: pd.Timedelta) -> float:
    """Planı mumlar üzerinde canlı takipçiyle işlet; net R (girilmediyse 0)."""
    for t, row in df.iterrows():
        for _, upd in tracker.step(v, float(row["high"]), float(row["low"]), float(row["close"]),
                                   (t + step).to_pydatetime()):
            v = v | upd
        if v["durum"] in ("kapandi", "iptal"):
            break
    if v["durum"] == "aktif":  # veri bitti: son fiyattan kapat
        m = tracker._mirror(v) if v["yon"] == "short" else v
        last = float(df["close"].iloc[-1])
        v["r_katsayi"] = tracker.r_multiple(m, -last if v["yon"] == "short" else last)
        v["durum"] = "kapandi"
    if v["durum"] != "kapandi":
        return 0.0
    e = v["giris_fiyati"]
    stop_pct = abs(e - v["stop"]) / e * 100
    return round(float(v["r_katsayi"]) - (FEE_PCT / stop_pct if stop_pct else 0), 3)


def replay_signal(s: dict, df: pd.DataFrame, step: pd.Timedelta) -> dict:
    base = _play(_variant(s, None), df, step)
    return {"gercek": base, **{a: round(_play(_variant(s, a), df, step) - base, 3) for a in ALTS}}


def run(kb: KnowledgeBase, limit: int = 20) -> list[str]:
    """Henüz geriye bakılmamış kapanan/iptal sinyalleri oynat; önemli yeni ders varsa kısa notlar döner."""
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")
    rows = [dict(r) for r in kb.db.execute(
        "SELECT * FROM sinyaller WHERE durum IN ('kapandi','iptal') AND geriye_bakis IS NULL "
        "AND COALESCE(cikis_zamani, bitis) <= ? ORDER BY id LIMIT ?", (cutoff, limit))]
    for s in rows:
        try:
            tf = _tf(s)
            step = pd.Timedelta(tf.replace("m", "min").replace("1d", "1D"))
            since = int(datetime.fromisoformat(s["olusturma"]).timestamp() * 1000)
            df = market_data.ohlcv(s["sembol"], tf, limit=1000, since_ms=since)
            end = datetime.fromisoformat(s["bitis"]) + timedelta(hours=1)
            df = df[df.index <= pd.Timestamp(end)]
            res = replay_signal(s, df, step) if len(df) else {"hata": "veri yok"}
        except Exception as exc:
            log.warning("geriye bakış %s: %s", s["id"], exc)
            res = {"hata": str(exc)[:80]}
        kb.update_signal(s["id"], geriye_bakis=json.dumps(res))
    return summarize(kb)


def summarize(kb: KnowledgeBase) -> list[str]:
    """Bütün geriye bakışlardan: hangi seçenek ANLAMLI biçimde daha iyi/kötü? Yeni bir sonuç çıktıysa not döner."""
    data = [json.loads(r[0]) for r in kb.db.execute(
        "SELECT geriye_bakis FROM sinyaller WHERE geriye_bakis IS NOT NULL")]
    data = [d for d in data if "gercek" in d]
    lines, changes = [f"🔁 Geriye bakış ({len(data)} gerçek sinyal yeniden oynandı):"], []
    for alt, name in ALTS.items():
        diffs = [d[alt] for d in data if alt in d]
        v, s = stats.verdict(diffs, MIN_N)
        word = {"iyi": "✅ daha iyi olurdu", "kotu": "❌ daha kötü olurdu", "belirsiz": "➖ fark belli değil",
                "az_veri": f"… en az {MIN_N} sinyal gerekiyor"}[v]
        lines.append(f"   • {name}: ortalama {s['ort']:+.2f}R fark ({s['n']} sinyal) {word}")
        key = f"geriye_bakis_{alt}"
        old = kb.setting(key)
        kb.set_setting(key, v)
        if v in ("iyi", "kotu") and old != v:
            changes.append(f"🔁 Gerçek sinyallerimi yeniden oynattım: {name}, ortalama {s['ort']:+.2f}R "
                           f"{'daha iyi' if v == 'iyi' else 'daha kötü'} olurdu ({s['n']} sinyal, şans değil).")
            kb.add_note("geriye_bakis", changes[-1], baslik=f"Geriye bakış: {name}", kaynak="geriye_bakis")
    kb.set_setting(SUMMARY_KEY, "\n".join(lines))
    return changes
