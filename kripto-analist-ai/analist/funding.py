"""Funding (fonlama) arbitrajı — sanal cüzdan (ücretsiz, LLM yok).

Nasıl çalışır: aynı coinden spotta ALIR, aynı miktarı vadelide SHORT açarsınız. Fiyat yükselse de düşse de
biri kazandırır öbürü kaybettirir (fiyattan bağımsız). Fonlama pozitifken vadelide long'lar short'lara her
8 saatte bir öder: bu ödemeyi toplarsınız.

Kural:
- Giriş: en likit coinler içinde fonlaması en yüksek olan, en az %{ENTER}/8 saat ise (≈ yıllık %22+).
- Çıkış: o coinin fonlaması eksiye dönünce (artık siz ödersiniz).
- Masraf: spot alım-satım %0,1 × 2 + vadeli açma-kapama %0,05 × 2 ≈ %0,3 (pozisyon büyüklüğünün).
- Cüzdanın yarısı spota, yarısı vadeli teminatına (1x short): pozisyon büyüklüğü = cüzdanın yarısı.
Riskler: fonlama aniden eksiye dönebilir; spot ile vadeli fiyatı arasında küçük fark (baz) oluşabilir;
borsa riski. Bunlar hesaba katılmadı, gerçek sonuç biraz farklı olur.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

log = logging.getLogger(__name__)

ENTER = 0.02          # % / 8 saat: en az bu kadar fonlama varsa gir
EXIT = 0.0            # fonlama bunun altına inerse çık
FEE_PCT = 0.3         # giriş + çıkış toplam masraf (% pozisyon)
SIZE_SHARE = 0.5      # pozisyon büyüklüğü = cüzdanın yarısı (öbür yarı vadeli teminatı)
BACKTEST_DAYS = 180
UNIVERSE = 20
WALLET_KEY = "fonlama_cuzdani"
START = 100.0


# ---------------- ortak: tek cüzdan, tek pozisyon, en yüksek fonlamaya dön ----------------

def rotate(series: dict[str, list[tuple[int, float]]], start: float = START) -> dict:
    """Geçmiş fonlama ödemeleriyle cüzdan: her ödeme anında pozisyondaysa ödemeyi al; fonlama < EXIT ise çık;
    pozisyon yoksa o anda en yüksek fonlamalı coin ≥ ENTER ise gir. {'kasa','islemler','gun'} döner."""
    times = sorted({t for s in series.values() for t, _ in s})
    at = {sym: dict(s) for sym, s in series.items()}
    bal, pos, trades = start, None, []
    for t in times:
        if pos:
            r = at[pos["sembol"]].get(t)
            if r is None:
                continue
            got = pos["buyukluk"] * r / 100
            bal += got
            pos["toplanan"] += got
            pos["odeme"] += 1
            if r < EXIT:
                bal -= pos["buyukluk"] * FEE_PCT / 200
                trades.append(pos | {"cikis": t, "net": round(pos["toplanan"] - pos["buyukluk"] * FEE_PCT / 100, 4)})
                pos = None
            continue
        now = [(at[s][t], s) for s in at if t in at[s]]
        if not now:
            continue
        r, sym = max(now)
        if r >= ENTER:
            size = bal * SIZE_SHARE
            bal -= size * FEE_PCT / 200
            pos = {"sembol": sym, "giris": t, "buyukluk": size, "toplanan": 0.0, "odeme": 0}
    if pos:  # dönem bitti: açık pozisyonu kapatmış say
        bal -= pos["buyukluk"] * FEE_PCT / 200
        trades.append(pos | {"cikis": times[-1], "net": round(pos["toplanan"] - pos["buyukluk"] * FEE_PCT / 100, 4)})
    days = (times[-1] - times[0]) / 86_400_000 if len(times) > 1 else 0
    return {"kasa": round(bal, 2), "islemler": trades, "gun": round(days, 1)}


def learn(kb, changes: list[str], series: dict | None = None) -> list[str]:
    """Son 180 günün gerçek fonlama ödemeleriyle cüzdan ne kazanırdı? (karar: gecmis_strateji_fonlama)"""
    from . import market_data, scanner

    if series is None:
        since = int((datetime.now(timezone.utc) - timedelta(days=BACKTEST_DAYS)).timestamp() * 1000)
        series = {}
        for sym in scanner.universe(limit=UNIVERSE):
            try:
                h = market_data.funding_history(sym, since)
                if h:
                    series[sym] = h
            except Exception as exc:
                log.warning("fonlama geçmişi %s: %s", sym, exc)
    if not series:
        return ["💸 Funding arbitrajı: fonlama geçmişi alınamadı."]
    res = rotate(series)
    tr, days = res["islemler"], res["gun"] or 1
    pct = res["kasa"] / START - 1
    yearly = ((1 + pct) ** (365 / days) - 1) * 100 if days > 0 and pct > -1 else 0.0
    v = "az_veri" if len(tr) < 3 else "iyi" if pct > 0 else "kotu"
    old = kb.setting("gecmis_strateji_fonlama")
    kb.set_setting("gecmis_strateji_fonlama", v)
    if old and old != v and v in ("iyi", "kotu"):
        changes.append("💸 Funding arbitrajı geçmiş veride " + ("kârlı çıktı" if v == "iyi" else "zarar ettirdi, durdurdum"))
    lines = [f"💸 Funding arbitrajı ({len(series)} coin, son {days:.0f} gün, spot al + vadeli short):",
             f"   100$ → {res['kasa']:.2f}$ ({pct * 100:+.2f}%, yıllık ~%{yearly:.0f}) · {len(tr)} pozisyon"
             + {"iyi": " ✅", "kotu": " ❌ durdurdum", "az_veri": " …", "belirsiz": ""}[v]]
    if tr:
        best = max(tr, key=lambda x: x["net"])
        lines.append(f"   en iyi: {best['sembol']} ({best['odeme']} ödeme, {best['net']:+.2f}$) · "
                     "fiyat riski yok ama fonlama eksiye dönebilir")
    return lines


# ---------------- canlı sanal cüzdan ----------------

def load(kb) -> dict:
    raw = kb.setting(WALLET_KEY)
    return json.loads(raw) if raw else {"kasa": START, "poz": None, "islemler": [], "baslangic": None}


def save(kb, w: dict) -> None:
    kb.set_setting(WALLET_KEY, json.dumps(w, ensure_ascii=False))


def step_wallet(w: dict, now_ms: int, rates_now: dict[str, float], paid: list[tuple[int, float]] | None) -> list[str]:
    """Cüzdanı bir adım ilerlet. rates_now: sembol -> şu anki fonlama (%/8s). paid: açık pozisyonun son
    tahsilattan bu yana ödenmiş fonlamaları. Kullanıcıya gidecek kısa mesajları döner."""
    msgs = []
    w["baslangic"] = w.get("baslangic") or now_ms
    pos = w.get("poz")
    if pos:
        for t, r in sorted(paid or []):
            if t <= pos["son_tahsil"]:
                continue
            got = pos["buyukluk"] * r / 100
            w["kasa"] += got
            pos["toplanan"] += got
            pos["son_tahsil"] = t
            pos["son_oran"] = r
        cur = rates_now.get(pos["sembol"], pos.get("son_oran", 0.0))
        if cur < EXIT:
            fee = pos["buyukluk"] * FEE_PCT / 200
            w["kasa"] -= fee
            net = pos["toplanan"] - pos["buyukluk"] * FEE_PCT / 100
            w["islemler"].append({"sembol": pos["sembol"], "net": round(net, 4), "giris": pos["giris"], "cikis": now_ms})
            msgs.append(f"💸 Funding cüzdanı: {pos['sembol']} fonlaması eksiye döndü (%{cur:+.3f}), pozisyonu "
                        f"kapattım. Bu pozisyon: {net:+.2f}$ · cüzdan {w['kasa']:.2f}$")
            w["poz"] = None
        return msgs
    if not rates_now:
        return msgs
    sym, r = max(rates_now.items(), key=lambda kv: kv[1])
    if r >= ENTER:
        size = w["kasa"] * SIZE_SHARE
        w["kasa"] -= size * FEE_PCT / 200
        w["poz"] = {"sembol": sym, "giris": now_ms, "son_tahsil": now_ms, "buyukluk": round(size, 2),
                    "toplanan": 0.0, "son_oran": r}
        msgs.append(f"💸 Funding cüzdanı (sanal): {sym} spot AL + aynı miktar vadeli SHORT. Fonlama %{r:.3f}/8 saat "
                    f"(yıllık ~%{r * 3 * 365:.0f}). Fiyattan bağımsız; her 8 saatte fonlama toplanır. "
                    f"Pozisyon {size:.0f}$ (cüzdanın yarısı).")
    return msgs


def current_rates(symbols: list[str]) -> dict[str, float]:
    """Şu anki fonlama oranları (%/8s), tek istekle."""
    from . import market_data

    ex = market_data._futures()
    out = {}
    try:
        allr = ex.fetch_funding_rates()
    except Exception as exc:
        log.warning("fonlama oranları alınamadı: %s", exc)
        return out
    for sym in symbols:
        fr = allr.get(f"{sym}:USDT")
        if fr and fr.get("fundingRate") is not None:
            out[sym] = round(float(fr["fundingRate"]) * 100, 4)
    return out


def run(kb) -> list[str]:
    """Saatte bir: cüzdanı güncelle (canlı)."""
    from . import market_data, scanner

    w = load(kb)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    pos = w.get("poz")
    if not pos and kb.setting("gecmis_strateji_fonlama") == "kotu":
        return []  # geçmiş veride zarar ettirdi: yeni pozisyon açma
    syms = [pos["sembol"]] if pos else scanner.universe(limit=UNIVERSE)
    rates = current_rates(syms)
    paid = market_data.funding_history(pos["sembol"], pos["son_tahsil"] + 1) if pos else None
    msgs = step_wallet(w, now_ms, rates, paid)
    save(kb, w)
    return msgs


def line(kb) -> str:
    w = load(kb)
    k = w["kasa"]
    icon = "⚪" if not w["islemler"] and not w.get("poz") else "🟢" if k >= START else "🔴"
    pos = w.get("poz")
    now = (f" · şu an {pos['sembol']} (toplanan {pos['toplanan']:+.2f}$)" if pos
           else " · şu an pozisyon yok (yeterli fonlama bekliyor)")
    return f"{icon} 💸 Funding cüzdanı: {START:.0f}$ → {k:.2f}$ ({(k / START - 1) * 100:+.1f}%) · {len(w['islemler'])} kapanan{now}"
