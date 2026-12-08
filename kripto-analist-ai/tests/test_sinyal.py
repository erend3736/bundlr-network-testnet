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


def short_sig(**kw):
    return sig(yon="short", giris_alt=100.0, giris_ust=102.0, stop=106.0, stop_guncel=106.0,
               hedef1=94.0, hedef2=86.0) | kw


def test_short_full_win():
    kinds, s = run(short_sig(), (99, 97, 98), (101, 99.5, 100.5), (101, 93, 93.5), (94, 85, 86))
    assert kinds == ["al", "tp1", "tp2"]
    assert s["giris_fiyati"] == 100.5 and s["stop_guncel"] == 100.5
    assert s["cikis_fiyati"] == 86 and s["r_katsayi"] == 1.91


def test_short_stop_loss():
    kinds, s = run(short_sig(), (101, 100.5, 101), (107, 102, 106.5))
    assert kinds == ["al", "stop"] and s["cikis_fiyati"] == 106 and s["r_katsayi"] == -1.0


def test_short_breakeven_after_tp1():
    kinds, s = run(short_sig(), (101, 100.5, 101), (98, 93.5, 94), (101.5, 96, 101))
    assert kinds == ["al", "tp1", "stop"] and s["sonuc"] == "tp1_basabas" and s["r_katsayi"] > 0


def test_short_manual_close_and_messages():
    s = short_sig(durum="aktif", giris_fiyati=101.0, kullanici="girdi", kullanici_giris=101.0)
    upd = tracker.manual_close(s, 98.0)
    assert upd["sonuc"] == "kullanici_kapatti" and upd["r_katsayi"] > 0
    text, buttons = tracker.message("stop", s, {"sonuc": "stop", "cikis_fiyati": 106.0, "r_katsayi": -1.0})
    assert "ŞİMDİ STOP OL" in text and "-4.95%" in text
    text, buttons = tracker.message("al", short_sig(), {"giris_fiyati": 101.0})
    assert "SHORT GİR" in text and buttons[0][1] == "g:1"
    assert tracker.message("tp1", short_sig(kullanici="girmedi"), {"stop_guncel": 101.0}) is None


def test_short_score_mirrors_long():
    from analist.scanner import score_short
    ana = {"fiyat": 90, "ema": {"20": 95, "50": 100, "200": 110}, "macd": {"histogram": -0.1, "histogram_onceki": 0.2},
           "rsi14": 50, "rsi14_onceki": 55, "bollinger": {"genislik_yuzdelik": 50}, "hacim_orani": 2.0,
           "atr_%": 2.0, "seviyeler": {"direncler": [95], "destekler": [80]}}
    ust = {"fiyat": 90, "ema": {"50": 100}}
    pts, why = score_short(ana, ust)
    assert pts >= 8 and "MACD aşağı kesişim" in why
    assert score(ana, ust)[0] < 0


def test_coins_in_headline():
    from analist.news import coins_in
    bases = {"BTC", "SOL", "PEPE", "ETH", "ONE"}
    assert coins_in("Solana ETF approved; PEPE jumps while BTC dips", bases) == {"SOL", "PEPE", "BTC"}
    assert coins_in("ONE thing the SEC said", bases) == set()


def test_migration_adds_columns(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE sinyaller (id INTEGER PRIMARY KEY, sembol TEXT)")
    c.commit(); c.close()
    kb = KnowledgeBase(db)
    cols = {r[1] for r in kb.db.execute("PRAGMA table_info(sinyaller)")}
    assert {"yon", "kullanici", "kullanici_giris", "kullanici_cikis"} <= cols


def test_short_summary_extracts_kisa():
    from analist.agent import short_summary
    rep = "## KISA\n- 📍 **BTC** 47.015 $, güçlü düşüş\n- 🧭 Karar: BEKLE\n\n## Teknik Görünüm\n| a | b |\nuzun metin"
    assert short_summary(rep) == "📍 BTC 47.015 $, güçlü düşüş\n🧭 Karar: BEKLE"
    assert short_summary("# Başlık\nsatır1\n|tablo|\nsatır2", 2) == "satır1\nsatır2"


def test_pump_detect():
    from analist import pump
    pump._history.clear(); pump._alerted.clear()
    t0 = 1_000_000.0
    for i in range(6):  # 5 dakika boyunca dakikada bir
        hits = pump.detect({"PEPE/USDT": (1.0 + 0.01 * i, 5e7), "BTC/USDT": (50000, 1e9),
                            "TINY/USDT": (1.0 + 0.05 * i, 1e5)}, now=t0 + 60 * i)
    assert [h["sembol"] for h in hits] == ["PEPE/USDT"] and hits[0]["tur"] == "pump"
    assert pump.detect({"PEPE/USDT": (1.2, 5e7)}, now=t0 + 400) == []  # bekleme süresi


def test_safe_leverage_and_margin():
    from analist.agent import safe_leverage, margin_for
    assert safe_leverage(1.5) == 5      # dar stop -> en fazla 5x
    assert safe_leverage(10) == 3       # %10 stop -> 3x (likidasyon ~%33)
    assert safe_leverage(40) == 1
    assert round(margin_for(2.0, 5)) == 20   # 100$ kasa, %2 risk, %2 stop, 5x -> 20$ teminat
    assert margin_for(0.7, 2) == 30          # dar stop: kasanın tamamı değil, en fazla %30


def test_signal_text_leverage():
    from analist import agent
    s = dict(id=7, sembol="ETH/USDT", yon="short", kaldirac=3, zaman_dilimi="5m", mod="kisa", giris_alt=2950,
             giris_ust=2980, olusturma_fiyati=2990, stop=3010, hedef1=2920, hedef2=2890, guven=0.72, gerekce="x",
             olusturma="2026-12-07T00:00:00+00:00", bitis="2026-12-07T02:00:00+00:00")
    t = agent.signal_text(s)
    assert t.startswith("📉 3x SHORT AÇ #7") and "teminat × 3x" in t and "likidasyon" in t


def test_short_summary_keeps_verdict():
    from analist.agent import short_summary
    rep = "\n".join([f"❌ C{i} short — neden" for i in range(12)] + ["🧭 KARAR: " + "Fed'i bekle " * 20])
    out = short_summary(rep, 5).splitlines()
    assert len(out) == 5 and out[-1].startswith("🧭 KARAR") and not out[-1].endswith("…")


def test_rule_plan_for_pump():
    from analist import pump
    hit = {"sembol": "ERA/USDT", "tur": "pump", "degisim_5dk": 5.9, "degisim_15dk": None, "fiyat": 0.0535}
    cand = {"yon": "long", "puan": 6, "nedenler": ["üst zaman dilimi yükselişte", "MACD yukarı kesişim"],
            "ana": {"fiyat": 0.0535, "atr14": 0.0006}}
    p = pump.plan_from(hit, cand, has_futures=True)
    assert p["giris_ust"] < 0.0535 and p["stop"] < p["giris_alt"] < p["hedef1"] < p["hedef2"]
    assert p["kaldirac"] <= 2 and p["mod"] == "kural"
    assert pump.plan_from(hit, cand | {"puan": 2}, True) is None          # teyit yok
    dump = hit | {"tur": "dump"}
    assert pump.plan_from(dump, cand | {"yon": "short"}, has_futures=False) is None  # vadeli yoksa short yok
    s = pump.plan_from(dump, cand | {"yon": "short"}, has_futures=True)
    assert s["hedef2"] < s["hedef1"] < s["giris_alt"] <= s["giris_ust"] < s["stop"]


def test_calls_since_counts_calls_not_coins(tmp_path):
    kb = KnowledgeBase(tmp_path / "c.db")
    for sym in ("A/USDT", "B/USDT", "C/USDT"):
        kb.log_analysis(sym, "tarama", "2026-12-07T10:00:00+00:00")   # elle /firsat: sayılmaz
    for sym in ("D/USDT", "E/USDT"):
        kb.log_analysis(sym, "anlik", "2026-12-07T11:00:00+00:00")    # tek inceleme, 2 coin
    kb.log_analysis("F/USDT", "pump", "2026-12-07T12:00:00+00:00")
    assert kb.calls_since("2026-12-07T00:00:00+00:00") == 2


def test_rule_learning_from_results(tmp_path):
    from analist import pump
    kb = KnowledgeBase(tmp_path / "l.db")
    hit = {"sembol": "X/USDT", "tur": "pump", "degisim_5dk": 6.0, "degisim_15dk": 8.0, "fiyat": 1.0}
    cand = {"yon": "long", "puan": 6, "nedenler": ["a"], "ana": {"fiyat": 1.0, "atr14": 0.01, "rsi14": 82}}
    key = pump.setup_key(hit, cand)
    assert key == "kural|pump|long|puan_orta|rsi_asiri"
    p = pump.plan_from(hit, cand, True, kb.setup_stats(key))
    assert p and p["kurulum"] == key and "0/10" in p["gerekce"]
    for r in (-1.0, -1.0, 0.8, -1.0, -1.0):   # 5 deneme, ortalama zarar: az veri, henüz yargı yok
        sid = kb.add_signal(**(p | {"bitis": NOW.isoformat()}))
        kb.update_signal(sid, durum="kapandi", sonuc="x", r_katsayi=r)
    st = kb.setup_stats(key)
    assert st["n"] == 5 and st["ort_r"] < 0
    assert pump.plan_from(hit, cand, True, st) is not None      # 5 sonuç şans olabilir
    for r in (-1.0, -1.0, -1.0, 0.5, -1.0, -1.0, -1.0):         # 12 deneme, açıkça zarar
        sid = kb.add_signal(**(p | {"bitis": NOW.isoformat()}))
        kb.update_signal(sid, durum="kapandi", sonuc="x", r_katsayi=r)
    st = kb.setup_stats(key)
    assert pump.plan_from(hit, cand, True, st) is None          # öğrendi: artık önermiyor
    assert kb.learned_summary()["kapanan_sinyal"] == 12


def test_rule_plan_for_instant_candidate_and_credit_error():
    from analist import pump
    from analist.telegram_bot import is_credit_error
    cand = {"yon": "short", "puan": 7, "nedenler": ["x"], "ana": {"fiyat": 10.0, "atr14": 0.1, "rsi14": 55}}
    p = pump.plan_from({"sembol": "Y/USDT", "tur": "anlik", "fiyat": 10.0}, cand, True)
    assert p["yon"] == "short" and p["kurulum"] == "kural|anlik|short|puan_guclu|rsi_normal"
    assert is_credit_error(Exception("Your credit balance is too low to access the Anthropic API"))
    assert not is_credit_error(Exception("timeout"))


def test_rule_plan_stop_not_too_tight():
    from analist import pump
    cand = {"yon": "short", "puan": 6, "nedenler": ["x"], "ana": {"fiyat": 5.194, "atr14": 0.008, "rsi14": 50}}
    p = pump.plan_from({"sembol": "INJ/USDT", "tur": "anlik", "fiyat": 5.194}, cand, True)
    mid = (p["giris_alt"] + p["giris_ust"]) / 2
    assert (p["stop"] / mid - 1) * 100 >= 1.19   # INJ'deki %0,7'lik stop artık yok
