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


def _size(s: dict, balance: float) -> tuple[float, float]:
    from .agent import margin_for

    sp, lev = stop_pct(s), float(s.get("kaldirac") or 1)
    return (margin_for(sp, lev, balance) * lev, sp) if sp > 0 else (0.0, 0.0)


def open_pnl(s: dict, balance: float, price: float | None) -> dict:
    """Açık işlem: Hedef 1'de cebe konan yarı ve şu an kapatılsa toplam kâr/zarar ($)."""
    from . import tracker

    size, sp = _size(s, balance)
    short = s.get("yon") == "short"
    m = tracker._mirror(s) if short else s
    out = {"cebe": None, "simdi": None}
    if not size or m.get("giris_fiyati") is None:
        return out
    risk = m["giris_fiyati"] - m["stop"]
    if s.get("tp1_vuruldu") and risk > 0:
        r_half = 0.5 * (m["hedef1"] - m["giris_fiyati"]) / risk
        out["cebe"] = round(size * r_half * sp / 100 - size * FEE_ROUND_TRIP / 2, 2)
    if price:
        r_now = tracker.r_multiple(m, -price if short else price)
        out["simdi"] = round(size * r_now * sp / 100 - size * FEE_ROUND_TRIP, 2)
    return out


def open_line(kb, s: dict, price: float | None) -> str:
    bal = simulate(closed_rows(kb), start_balance(kb))["kasa"]
    o = open_pnl(s, bal, price)
    parts = []
    if o["cebe"] is not None:
        parts.append(f"yarısından cebe konan {o['cebe']:+.2f}$")
    if o["simdi"] is not None:
        parts.append(f"şimdi kapatsan toplam {o['simdi']:+.2f}$")
    return f"#{s['id']} {s['sembol']}: " + (" · ".join(parts) if parts else "henüz girişte")


# ---------------- deneme cüzdanı: yalnız pump & dump, sabit %1 stop / %3 hedef ----------------
# Gölge deneme (replay.py) her kapanan gerçek pump/dump sinyalini bir de sabit %1/%3 ile oynatır.
# Bu cüzdan o sonuçlarla 100$'dan başlar. Her işleme kasanın %50'si teminat olarak girer, yarısı kenarda kalır
# (kitaplardaki kural: tek işlemde kasanın küçük bir kısmı riske girmeli; %1 stopta bu, 1x'te %0,5, 2x'te %1).
# Adil olsun diye karşılaştırma cüzdanı AYNI pump/dump sinyallerini şimdiki stop/hedefle, aynı teminat ve
# kaldıraçla oynatır: fark yalnız çıkış kuralından gelir.
import os

EXPERIMENT_MARGIN_PCT = float(os.getenv("ANALIST_DENEME_TEMINAT", "50"))


def _replayed_pumpdump(kb) -> list[dict]:
    import json

    rows = kb.db.execute(
        "SELECT * FROM sinyaller WHERE durum='kapandi' "
        "AND geriye_bakis LIKE '%sabit_1_3%' AND (kurulum LIKE 'kural|pump|%' OR kurulum LIKE 'kural|dump|%')")
    out = []
    for r in rows:
        try:
            res = json.loads(r["geriye_bakis"])
            out.append({"id": r["id"], "sembol": r["sembol"], "yon": r["yon"], "cikis_zamani": r["cikis_zamani"],
                        "kaldirac": float(r["kaldirac"] or 1), "stop_pct": stop_pct(dict(r)),
                        "gercek": float(res["gercek"]), "sabit": float(res["gercek"]) + float(res["sabit_1_3"])})
        except (KeyError, TypeError, ValueError):
            continue
    return out


def simulate_r(items: list[dict], key: str, start: float = 100.0, fixed_stop: float | None = None) -> dict:
    """R sonuçlarından kasa: her işleme kasanın EXPERIMENT_MARGIN_PCT %'i teminat, sinyalin kaldıracıyla girer.
    Kâr/zarar = teminat × kaldıraç × R × stop % (komisyon R'nin içinde)."""
    bal, trades = start, []
    for it in sorted(items, key=lambda x: x.get("cikis_zamani") or ""):
        sp = fixed_stop if fixed_stop else it["stop_pct"]
        margin = bal * EXPERIMENT_MARGIN_PCT / 100
        pnl = margin * it["kaldirac"] * it[key] * sp / 100
        bal += pnl
        trades.append({"id": it["id"], "sembol": it["sembol"], "yon": it["yon"], "kar": round(pnl, 2),
                       "teminat": round(margin, 2), "kasa": round(bal, 2)})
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


def experiment(kb, start: float = 100.0) -> tuple[dict, dict]:
    """(deneme cüzdanı: pump/dump + sabit %1/%3, karşılaştırma: aynı işlemler şimdiki ayarla)"""
    from .replay import FIXED_STOP

    items = _replayed_pumpdump(kb)
    return simulate_r(items, "sabit", start, FIXED_STOP), simulate_r(items, "gercek", start)
