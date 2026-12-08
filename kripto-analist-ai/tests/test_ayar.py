"""Ücretsiz kural planlarının öğrenilen ayarları (ağ/API gerektirmez)."""
from datetime import datetime, timedelta, timezone

import pandas as pd

from analist import pump, rule_params as rp
from analist.knowledge import KnowledgeBase

CAND = {"yon": "long", "puan": 6, "nedenler": ["x"],
        "ana": {"fiyat": 100.0, "atr14": 0.5, "rsi14": 60,
                "seviyeler": {"destekler": [97.0, 95.0], "direncler": [103.0]}}}
HIT = {"sembol": "Z/USDT", "tur": "anlik", "fiyat": 100.0}


def test_clamp_enforces_safety_bounds():
    p = rp.clamp({"stop_atr": 50, "max_kaldirac": 10, "min_stop_pct": 0.1, "stop_yontemi": "uydurma",
                  "hedef1_r": 2.0, "hedef2_r": 1.0})
    assert p["stop_atr"] == 5.0 and p["max_kaldirac"] == 3.0 and p["min_stop_pct"] == 0.8
    assert p["stop_yontemi"] == "atr" and p["hedef2_r"] > p["hedef1_r"]


def test_structure_stop_goes_beyond_support():
    p = rp.clamp({"stop_yontemi": "yapi"})
    plan = pump.plan_from(HIT, CAND, True, params=p)
    # giriş bölgesi 98.75-99.75; altındaki en yakın destek 97 -> stop 97 - 0.25 = 96.75
    assert abs(plan["stop"] - 96.75) < 1e-9 and "yapı" in plan["gerekce"]
    assert plan["_sure_saat"] == p["sure_saat"]


def test_learned_filters_block_plans():
    hot = CAND | {"ana": CAND["ana"] | {"rsi14": 70}}
    assert pump.plan_from(HIT, hot, True, params=rp.clamp({"long_max_rsi": 65})) is None
    assert pump.plan_from(HIT, CAND, True, params=rp.clamp({"min_puan": 7})) is None
    wild = CAND | {"ana": CAND["ana"] | {"atr14": 1.5}}      # 5 ATR = %7,5 stop gerekir
    assert pump.plan_from(HIT, wild, True, params=rp.clamp({"stop_atr": 5.0, "max_stop_pct": 5.0})) is None


def test_review_stops_and_self_tune(tmp_path, monkeypatch):
    kb = KnowledgeBase(tmp_path / "a.db")
    past = (datetime.now(timezone.utc) - timedelta(hours=8)).isoformat(timespec="seconds")
    for _ in range(6):
        sid = kb.add_signal(sembol="Z/USDT", yon="long", mod="kural", zaman_dilimi="5m", bitis=past,
                            olusturma_fiyati=100, giris_alt=99, giris_ust=100, stop=98, hedef1=101,
                            hedef2=102, guven=0.5, gerekce="t")
        kb.update_signal(sid, durum="kapandi", sonuc="stop", r_katsayi=-1.0, cikis_zamani=past)
    # stop'tan sonra fiyat hedef 1'e (101) çıkmış: stop dar
    monkeypatch.setattr(rp.market_data, "ohlcv",
                        lambda *a, **k: pd.DataFrame({"high": [100.5, 101.2], "low": [97.5, 99.0]}))
    assert rp.review_stops(kb) == 6
    before = rp.load(kb)["stop_atr"]
    note = rp.self_tune(kb)
    assert note and "genişletiyorum" in note and rp.load(kb)["stop_atr"] == before + 0.25
    assert rp.self_tune(kb) is None                      # aynı incelemelerle ikinci kez ayar yapmaz
    assert kb.learned_summary()["ayar_degisikligi"] == 1


def test_claude_changes_are_gradual():
    from analist.learning import MAX_STEP
    lo, hi = rp.BOUNDS["stop_atr"]
    cur, wanted = 2.5, 5.0
    step = (hi - lo) * MAX_STEP
    assert cur + max(-step, min(step, wanted - cur)) == 2.5 + 0.875


def test_virtual_portfolio(tmp_path):
    from analist import portfolio
    kb = KnowledgeBase(tmp_path / "p.db")
    rows = []
    for i, (r, t) in enumerate([(2.0, "2026-12-07T10:00"), (-1.0, "2026-12-07T11:00")], 1):
        sid = kb.add_signal(sembol="FF/USDT", yon="short", kaldirac=2, mod="kural", zaman_dilimi="5m",
                            bitis=t, olusturma_fiyati=100, giris_alt=99, giris_ust=101, stop=103, hedef1=96,
                            hedef2=94, guven=0.5, gerekce="t")
        kb.update_signal(sid, durum="kapandi", sonuc="x", r_katsayi=r, giris_fiyati=100.0, cikis_zamani=t,
                         kullanici="girdi", kullanici_giris=100.0)
    sim = portfolio.simulate(portfolio.closed_rows(kb), 100)
    # stop %3, 2x -> teminat 100*2/(3*2)=33.3 -> en fazla %30 = 30$, büyüklük 60$
    # +2R: 60*0.06=+3.6 -0.06 komisyon ; -1R: ~ -1.8*... bileşik
    assert sim["islem"] == 2 and sim["kazanan"] == 1
    assert 101 < sim["kasa"] < 102.5 and sim["islemler"][0]["teminat"] == 30.0
    assert "Sanal kasa" in portfolio.virtual_line(kb, 2)
    kb.set_setting(portfolio.START_KEY, "500")
    assert portfolio.start_balance(kb) == 500


def test_open_pnl_short_half():
    from analist import portfolio
    s = dict(id=2, sembol="INJ/USDT", yon="short", durum="aktif", giris_alt=5.19, giris_ust=5.21,
             giris_fiyati=5.202, stop=5.27, stop_guncel=5.202, hedef1=5.1636, hedef2=5.1201,
             tp1_vuruldu=1, kaldirac=2)
    o = portfolio.open_pnl(s, 100, 5.15)
    assert o["cebe"] > 0 and o["simdi"] > o["cebe"]
    assert portfolio.open_pnl(s | {"tp1_vuruldu": 0}, 100, None)["cebe"] is None


def test_plan_reason_low_score():
    from analist import pump
    from analist.rule_params import DEFAULTS
    cand = {"yon": "long", "puan": 2, "ana": {"fiyat": 1.0, "atr14": 0.01, "rsi14": 60, "seviyeler": {}}}
    why = []
    assert pump.plan_from({"tur": "pump"}, cand, True, None, DEFAULTS, why) is None
    assert "puanı 2" in why[0]
    why = []
    hot = cand | {"puan": 6, "ana": cand["ana"] | {"rsi14": 92}}
    assert pump.plan_from({"tur": "pump"}, hot, True, None, DEFAULTS, why) is None
    assert "RSI 92" in why[0]
