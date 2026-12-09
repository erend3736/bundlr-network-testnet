"""Haftalık karne (ücretsiz): son 7 günün sinyalleri, sanal kasa, en iyi/en kötü kurulum ve öğrenilenler."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from . import portfolio, stats
from .knowledge import KnowledgeBase

KURULUM_ADI = {"anlik": "kısa vade kural", "pump": "pump", "dump": "dump", "cekilme": "geri çekilme",
               "haber": "haber + teyit", "dip": "haber sonrası dipten alım", "orta": "orta vade kural",
               "uzun": "uzun vade kural", "listeleme": "listeleme duyurusu", "trend": "trend takibi"}


def _setup_name(k: str | None) -> str:
    if not k:
        return "?"
    p = k.split("|")
    if p[0] == "claude":
        return f"Claude {p[1] if len(p) > 1 else ''} {p[2].upper() if len(p) > 2 else ''}".strip()
    return f"{KURULUM_ADI.get(p[1], p[1])} {p[2].upper()}" if len(p) > 2 else k


def weekly(kb: KnowledgeBase, days: int = 7) -> str:
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds")
    rows = [dict(r) for r in kb.db.execute(
        "SELECT * FROM sinyaller WHERE durum='kapandi' AND r_katsayi IS NOT NULL AND cikis_zamani >= ?", (since,))]
    lines = [f"📒 HAFTALIK KARNE (son {days} gün)"]
    if not rows:
        lines.append("Bu hafta kapanan işlem yok.")
    else:
        s = stats.summarize([r["r_katsayi"] for r in rows])
        lines.append(f"Sinyaller: {stats.describe(s)} · toplam {sum(r['r_katsayi'] for r in rows):+.2f}R")
        mine = [r for r in rows if r.get("kullanici") == "girdi"]
        if mine:
            lines.append(f"Senin girdiklerin: {len(mine)} işlem, {sum(r['r_katsayi'] > 0 for r in mine)} kazanç, "
                         f"toplam {sum(r['r_katsayi'] for r in mine):+.2f}R")
        groups: dict[str, list[float]] = {}
        for r in rows:
            groups.setdefault(_setup_name(r.get("kurulum")), []).append(r["r_katsayi"])
        ranked = sorted(groups.items(), key=lambda kv: sum(kv[1]), reverse=True)
        best, worst = ranked[0], ranked[-1]
        lines.append(f"En iyi tür: {best[0]} ({len(best[1])} işlem, {sum(best[1]):+.2f}R)")
        if len(ranked) > 1:
            lines.append(f"En kötü tür: {worst[0]} ({len(worst[1])} işlem, {sum(worst[1]):+.2f}R)")
    # Sanal kasa: haftanın başı ve şimdi
    start = portfolio.start_balance(kb)
    all_closed = portfolio.closed_rows(kb, only_user=True)
    before = portfolio.simulate([r for r in all_closed if (r.get("cikis_zamani") or "") < since], start)["kasa"]
    now = portfolio.simulate(all_closed, start)["kasa"]
    if all_closed:
        lines.append(f"💰 Sanal kasa: {before:.2f}$ → {now:.2f}$ ({now - before:+.2f}$ bu hafta)")
    notes = [dict(r) for r in kb.db.execute(
        "SELECT tur, icerik FROM notlar WHERE tur IN ('ayar_degisikligi') AND olusturma >= ? ORDER BY id DESC LIMIT 3",
        (since,))]
    if notes:
        lines.append("🧠 Bu hafta değiştirdiğim ayarlar:")
        lines += [f"• {n['icerik'].splitlines()[0][:160]}" for n in notes]
    bt = kb.setting("gecmis_deneme_ozet")
    if bt:
        lines.append(bt.splitlines()[0])
    lines.append("Not: az işlemle çıkan sonuçlar şans olabilir; asıl kararı birkaç haftalık veriyle veriyorum.")
    return "\n".join(lines)
