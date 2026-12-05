"""Sinyal takibi ve tarayıcı puanı testleri (ağ/API gerektirmez)."""
from datetime import datetime, timedelta, timezone

from analist import tracker
from analist.knowledge import KnowledgeBase
from analist.scanner import score

NOW = datetime(2026, 12, 5, 12, tzinfo=timezone.utc)


def sig(**kw):
    base = dict(id=1, sembol="SOL/USDT", durum="bekliyor", giris_alt=100.0, giris_ust=102.0, stop=96.0,
                stop_guncel=96.0, hedef1=108.0, hedef2=116.0, tp1_vuruldu=0, giris_fiyati=None,
                bitis=(NOW + timedelta(hours=24)).isoformat())
    return base | kw


def run(s, *prices):
    """prices: (high, low, last) adımları; olay türlerini döndürür."""
    kinds = []
    for h, l, last in prices:
        for kind, upd in tracker.step(s, h, l, last, NOW):
            kinds.append(kind)
            s = s | upd
    return kinds, s


def test_full_win():
    kinds, s = run(sig(), (105, 103, 104), (102, 100.5, 101), (109, 101, 108.5), (117, 108, 116))
    assert kinds == ["al", "tp1", "tp2"]
    assert s["sonuc"] == "hedef2" and s["r_katsayi"] > 2


def test_stop_loss():
    kinds, s = run(sig(), (101.5, 101, 101), (100, 95, 95.5))
    assert kinds == ["al", "stop"] and s["sonuc"] == "stop" and s["r_katsayi"] == -1.0


def test_breakeven_after_tp1():
    kinds, s = run(sig(), (101.5, 101, 101), (108.5, 104, 108), (106, 100.9, 101))
    assert kinds == ["al", "tp1", "stop"] and s["sonuc"] == "tp1_basabas" and s["r_katsayi"] > 0


def test_not_entered_expires():
    kinds, s = run(sig(bitis=(NOW - timedelta(minutes=1)).isoformat()), (110, 105, 106))
    assert kinds == ["iptal"] and s["sonuc"] == "girilmedi"


def test_entry_and_stop_same_step_is_conservative():
    kinds, _ = run(sig(), (120, 90, 100))
    assert kinds == ["al", "stop"]


def test_signal_db_roundtrip(tmp_path):
    kb = KnowledgeBase(tmp_path / "s.db")
    sid = kb.add_signal(sembol="SOL/USDT", mod="orta", zaman_dilimi="1h", bitis=NOW.isoformat(),
                        olusturma_fiyati=103, giris_alt=100, giris_ust=102, stop=96, hedef1=108, hedef2=116,
                        guven=0.65, gerekce="test")
    assert kb.open_signals()[0]["stop_guncel"] == 96
    kb.update_signal(sid, durum="kapandi", sonuc="hedef2", r_katsayi=2.3)
    st = kb.signal_stats()
    assert st["genel"]["kazanma_%"] == 100.0 and st["orta"]["toplam_R"] == 2.3


def snap(price, e20, e50, e200, rsi, rsi_prev, h, hp):
    return {"fiyat": price, "ema": {"20": e20, "50": e50, "200": e200}, "rsi14": rsi, "rsi14_onceki": rsi_prev,
            "macd": {"histogram": h, "histogram_onceki": hp}, "bollinger": {"genislik_yuzdelik": 50},
            "hacim_orani": 1.0, "seviyeler": {"direncler": [], "destekler": []}, "atr_%": 2.0,
            "trend_rejimi": ""}


def test_score_prefers_aligned_uptrend():
    good, _ = score(snap(110, 108, 105, 100, 48, 44, 0.1, -0.1), snap(110, 0, 100, 90, 60, 58, 1, 1))
    bad, _ = score(snap(90, 92, 95, 100, 80, 78, -0.1, 0.1), snap(90, 0, 100, 110, 40, 42, -1, -1))
    assert good >= 3 > bad
