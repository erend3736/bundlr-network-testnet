"""Ağ ve API anahtarı gerektirmeyen çekirdek testler: python -m pytest tests"""
import numpy as np
import pandas as pd

from analist import technical
from analist.knowledge import KnowledgeBase
from analist.learning import score
from analist.library import chunks


def synthetic(n=300, drift=0.001, seed=1):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(drift, 0.02, n)))
    idx = pd.date_range("2026-01-01", periods=n, freq="D", tz="UTC")
    return pd.DataFrame(
        {"open": close, "high": close * 1.01, "low": close * 0.99, "close": close,
         "volume": rng.uniform(1e3, 2e3, n)}, index=idx)


def test_snapshot_fields():
    s = technical.snapshot(synthetic())
    assert 0 <= s["rsi14"] <= 100
    assert s["ema"]["200"] is not None
    assert all(v > s["fiyat"] for v in s["seviyeler"]["direncler"])
    assert all(v < s["fiyat"] for v in s["seviyeler"]["destekler"])


def test_uptrend_regime():
    df = synthetic(drift=0.01)
    assert technical.snapshot(df)["trend_rejimi"] == "güçlü yükseliş trendi"


def test_rsi_extremes():
    up = pd.Series(np.arange(1, 100, dtype=float))
    assert technical.rsi(up).iloc[-1] == 100


def test_kb_search_and_stats(tmp_path):
    kb = KnowledgeBase(tmp_path / "t.db")
    kb.add_note("kitap_dersi", "Bollinger sıkışması sonrası hacimli kırılımı bekle", "Sıkışma", "Murphy")
    assert kb.search("bollinger kırılım")[0]["kaynak"] == "Murphy"
    assert kb.search("sıkısma")  # aksan duyarsız (ş→s)
    assert kb.search("hacim")  # önek: hacimli
    assert "Çalışma Kitabı" in kb.playbook()
    pid = kb.add_prediction(sembol="BTC/USDT", bitis="2000-01-01T00:00:00+00:00", giris_fiyati=100,
                            yon="yukari", hedef=110, gecersizlik=95, guven=0.7, gerekce="test")
    assert [p["id"] for p in kb.due_predictions()] == [pid]
    kb.close_prediction(pid, {"sonuc": "hedef", "yon_dogru": True})
    st = kb.stats()
    assert st["yon_isabeti_%"] == 100.0 and abs(st["brier_skoru"] - 0.09) < 1e-9


def _path(highs, lows):
    idx = pd.date_range("2026-01-01", periods=len(highs), freq="h", tz="UTC")
    return pd.DataFrame({"high": highs, "low": lows, "close": [(h + l) / 2 for h, l in zip(highs, lows)]}, index=idx)


def test_score_target_and_stop():
    pred = {"giris_fiyati": 100, "yon": "yukari", "hedef": 110, "gecersizlik": 95}
    assert score(pred, _path([105, 111], [99, 104]))["sonuc"] == "hedef"
    r = score(pred, _path([103, 112], [94, 100]))
    assert r["sonuc"] == "gecersiz" and not r["yon_dogru"]
    short = {"giris_fiyati": 100, "yon": "asagi", "hedef": 90, "gecersizlik": 105}
    assert score(short, _path([101, 99], [89, 95]))["sonuc"] == "hedef"


def test_chunks():
    text = "\n\n".join("x" * 5000 for _ in range(5)) + "\n\n" + "y" * 30000
    parts = chunks(text, 12000)
    assert all(len(p) <= 12002 for p in parts)
    assert "".join(parts).replace("\n", "") == text.replace("\n", "")


def test_news_importance_and_breaking():
    from analist import news
    assert news.importance("Major exchange hacked, $200M stolen") >= 3
    assert news.importance("SON DAKİKA: SPK kripto borsasına yasak getirdi") >= 3
    assert news.importance("Ethereum price analysis for today") == 0
    items = [{"baslik": "Exchange hacked", "onem": 3, "kaynak": "a", "url": "u1"},
             {"baslik": "Exchange hacked!", "onem": 3, "kaynak": "b", "url": "u2"},
             {"baslik": "Weekly recap", "onem": 0, "kaynak": "c", "url": "u3"}]
    assert [i["url"] for i in news.breaking(items)] == ["u1"]


def test_select_book_lessons_prefers_category_and_consensus():
    from analist.learning import select_book_lessons
    rows = [
        {"kaynak": "A", "baslik": "x", "icerik": "[risk_yonetimi] Her işlemde stop emri koymadan pozisyon açma"},
        {"kaynak": "B", "baslik": "x", "icerik": "[risk_yonetimi] Stop emri koymadan asla pozisyon açma"},
        {"kaynak": "C", "baslik": "x", "icerik": "[risk_yonetimi] Pozisyon açarken stop emri koymadan girme"},
        {"kaynak": "A", "baslik": "x", "icerik": "[diger] Bitcoin 2009 yılında ortaya çıktı"},
        {"kaynak": "B", "baslik": "x", "icerik": "[teknik] Hacimsiz kırılımlara güvenme, teyit bekle"},
    ]
    out = select_book_lessons(rows, limit=3)
    assert out[0]["kategori"] == "risk_yonetimi" and out[0]["destek"] == 3   # 3 kitapta geçiyor
    assert sum(o["kategori"] == "risk_yonetimi" for o in out) == 1          # kopyalar tek temsilci
    assert [o["kategori"] for o in out] == ["risk_yonetimi", "teknik", "diger"]
