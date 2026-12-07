"""Sanal kasa: sinyallere botun önerdiği teminat ve kaldıraçla girilmiş gibi kâr/zarar hesabı.

Gerçek para kullanılmaz. Her işlemde:
  teminat   = agent.margin_for(stop %, kaldıraç, o anki kasa)   (stop'ta kasanın ~%2'si gider, en fazla %30 teminat)
  kâr/zarar = teminat × kaldıraç × (R × stop %) − komisyon
  komisyon  = işlem büyüklüğü × %0,1 (Binance vadeli giriş + çıkış, yaklaşık)
Kasa bileşik büyür: her işlem bir öncekinin sonucundaki kasayla açılır.
"""
from __future__ import annotations

FEE_ROUND_TRIP = 0.001  # %0,1


def stop_pct(s: dict) -> float:
    # R katsayısı botun giriş fiyatına göre hesaplanır; tutarlılık için stop %'si de ona göre
    entry = s.get("giris_fiyati") or s.get("kullanici_giris") or (s["giris_alt"] + s["giris_ust"]) / 2
    return abs(s["stop"] / entry - 1) * 100


def trade_pnl(s: dict, balance: float) -> tuple[float, float]:
    """(kâr/zarar $, kullanılan teminat $) — kapanmış bir sinyal için."""
    from .agent import margin_for

    sp, lev = stop_pct(s), float(s.get("kaldirac") or 1)
    if sp <= 0:
        return 0.0, 0.0
    margin = margin_for(sp, lev, balance)
    size = margin * lev
    pnl = size * (float(s.get("r_katsayi") or 0) * sp / 100) - size * FEE_ROUND_TRIP
    return pnl, margin


def simulate(rows: list[dict], start: float = 100.0) -> dict:
    """rows: kapanmış sinyaller (kapanış sırasına göre)."""
    bal, trades = start, []
    for s in sorted(rows, key=lambda r: r.get("cikis_zamani") or ""):
        pnl, margin = trade_pnl(s, bal)
        bal += pnl
        trades.append({"id": s["id"], "sembol": s["sembol"], "yon": s.get("yon", "long"),
                       "kar": round(pnl, 2), "teminat": round(margin, 2), "kasa": round(bal, 2)})
    wins = [t for t in trades if t["kar"] > 0]
    peak, max_dd = start, 0.0
    for t in trades:
        peak = max(peak, t["kasa"])
        max_dd = max(max_dd, (peak - t["kasa"]) / peak * 100)
    return {
        "baslangic": start, "kasa": round(bal, 2), "kar": round(bal - start, 2),
        "kar_%": round((bal / start - 1) * 100, 2), "islem": len(trades), "kazanan": len(wins),
        "en_iyi": max(trades, key=lambda t: t["kar"]) if trades else None,
        "en_kotu": min(trades, key=lambda t: t["kar"]) if trades else None,
        "en_buyuk_dusus_%": round(max_dd, 1), "islemler": trades,
    }


START_KEY = "sanal_kasa_baslangic"


def start_balance(kb) -> float:
    v = kb.setting(START_KEY)
    return float(v) if v else 100.0


def closed_rows(kb, only_user: bool = True) -> list[dict]:
    q = "SELECT * FROM sinyaller WHERE durum='kapandi' AND r_katsayi IS NOT NULL"
    if only_user:
        q += " AND kullanici='girdi'"
    return [dict(r) for r in kb.db.execute(q)]


def virtual_line(kb, sid: int) -> str:
    """Kapanan bir işlemin sanal kasadaki sonucu (yalnız 'girdim' denenler)."""
    sim = simulate(closed_rows(kb), start_balance(kb))
    t = next((x for x in sim["islemler"] if x["id"] == sid), None)
    if not t:
        return ""
    return (f"\n💰 Sanal kasa: bu işlem {t['kar']:+.2f}$ (teminat {t['teminat']:.0f}$) → "
            f"kasa {sim['kasa']:.2f}$ ({sim['kar_%']:+.1f}%) · /sanal")
