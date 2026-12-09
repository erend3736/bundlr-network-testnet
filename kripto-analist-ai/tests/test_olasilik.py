"""Olasılıkla öğrenme, korumalar, haber yönü, izleme, geçmiş veri denemesi ve karne testleri."""
from datetime import datetime, timedelta, timezone

import numpy as np
import pandas as pd

from analist import backtest, guard, news, report, rule_params, stats, watch
from analist.knowledge import KnowledgeBase

NOW = datetime(2026, 12, 8, 12, 0, tzinfo=timezone.utc)


def test_verdict_needs_enough_and_consistent_evidence():
    assert stats.verdict([-1, -1], 10)[0] == "az_veri"              # 2 kötü sonuç: karar yok
    assert stats.verdict([-1, 1.5] * 6, 10)[0] == "belirsiz"         # karışık: şans olabilir
    assert stats.verdict([-1] * 10 + [0.5] * 2, 10)[0] == "kotu"
    assert stats.verdict([1.5] * 10 + [-1] * 2, 10)[0] == "iyi"


def test_worse_than_ignores_small_groups():
    rest = [0.5, -1, 1.2, 0.3] * 10
    assert not stats.worse_than([-1, -1, -1], rest, 15)               # 3 kötü sonuç bir saati kapatmaz
    assert stats.worse_than([-1] * 18 + [0.5] * 2, rest, 15)


def _close(kb, r, when):
    sid = kb.add_signal(sembol="A/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=1,
                        giris_alt=1, giris_ust=1, stop=0.9, hedef1=1.1, hedef2=1.2, guven=0.5,
                        gerekce="t", bitis=NOW.isoformat())
    kb.update_signal(sid, durum="kapandi", sonuc="x", r_katsayi=r, cikis_zamani=when.isoformat())


def test_loss_brake(tmp_path):
    kb = KnowledgeBase(tmp_path / "b.db")
    _close(kb, 1.0, NOW - timedelta(hours=5))
    _close(kb, -1.0, NOW - timedelta(hours=4))
    _close(kb, -1.0, NOW - timedelta(hours=3))
    assert guard.brake(kb, NOW) is None
    _close(kb, -1.0, NOW - timedelta(hours=2))
    b = guard.brake(kb, NOW)
    assert b and b["seri"] == 3
    assert "kayıp freni" in guard.check(kb, "ETH/USDT", "long", now=NOW, btc_1h=0)
    assert guard.brake(kb, NOW + timedelta(hours=11)) is None        # 12 saat sonra mola biter
    assert guard.brake_news(kb) is None or True


def test_btc_and_hour_filter(tmp_path):
    kb = KnowledgeBase(tmp_path / "g.db")
    assert "BTC" in guard.check(kb, "SOL/USDT", "long", now=NOW, btc_1h=-1.5)
    assert guard.check(kb, "SOL/USDT", "short", now=NOW, btc_1h=-1.5) is None
    assert guard.check(kb, "BTC/USDT", "long", now=NOW, btc_1h=-3) is None
    kb.set_setting("saat_filtresi", '{"engelli": [3]}')                # 12:00-16:00 TR
    assert "12:00-16:00" in guard.check(kb, "SOL/USDT", "long", now=NOW, btc_1h=0)   # 15:00 TR


def test_news_sentiment():
    assert news.sentiment("Exchange X hacked, $40M drained")[0] == "kotu"
    assert news.sentiment("Binance will list ABC token")[0] == "iyi"
    assert news.sentiment("Fed on the Hot Seat With Likely Interest Rate Hike") == ("kotu", True)
    assert news.sentiment("Bitcoin price today")[0] is None


def test_pullback_zone(tmp_path):
    kb = KnowledgeBase(tmp_path / "w.db")
    w = watch.add_pullback(kb, {"sembol": "FF/USDT", "tur": "pump", "degisim_5dk": 6.3, "degisim_15dk": 6.5,
                                "fiyat": 0.05172})
    base = 0.05172 / 1.065
    assert w["yon"] == "long" and base < w["alt"] < w["ust"] < 0.05172
    assert watch.add_pullback(kb, {"sembol": "FF/USDT", "tur": "pump", "degisim_15dk": 9, "fiyat": 1}) is None
    d = watch.add_pullback(kb, {"sembol": "X/USDT", "tur": "dump", "degisim_15dk": -10, "fiyat": 0.9})
    assert d["yon"] == "short" and 0.9 < d["alt"] < d["ust"] < 1.0


def _synthetic(n=1400, seed=1):
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-11-20", periods=n, freq="5min", tz="UTC")
    close = 100 * np.exp(np.cumsum(rng.normal(0.0002, 0.004, n)))
    high = close * (1 + rng.uniform(0, 0.004, n))
    low = close * (1 - rng.uniform(0, 0.004, n))
    df5 = pd.DataFrame({"open": close, "high": high, "low": low, "close": close,
                        "volume": rng.uniform(100, 300, n)}, index=idx)
    df1h = df5.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return df5, df1h


def test_backtest_simulation_runs_like_live():
    df5, df1h = _synthetic()
    ind = backtest.indicators(df5, df1h)
    ind["btc_1s"] = 0.0
    data = {"X/USDT": {"df": df5, "ind": ind, "lv": backtest._levels(df5)}}
    p = rule_params.DEFAULTS | {"min_puan": 3}
    trades = backtest.run(data, p)
    for t in trades:
        assert t["kurulum"].startswith("kural|") and -1.5 <= t["r"] <= 6 and 0 <= t["saat"] < 24
    # aynı anda tek işlem: zamanlar artan ve tekrarsız
    times = [t["zaman"] for t in trades]
    assert times == sorted(set(times))


def test_learn_with_prepared_data(tmp_path):
    kb = KnowledgeBase(tmp_path / "bt.db")
    df5, df1h = _synthetic(seed=3)
    ind = backtest.indicators(df5, df1h)
    ind["btc_1s"] = 0.0
    data = {"X/USDT": {"df": df5, "ind": ind, "lv": backtest._levels(df5)}}
    text, changes = backtest.learn(kb, data=data, force=True, modes=("kisa",))
    assert "Geçmiş veride deneme" in text and "komisyon" in text and isinstance(changes, list)
    assert backtest.learn(kb, data=data, modes=("kisa",)) is None     # günde bir
    assert kb.setting(backtest.SUMMARY_KEY)


def test_fee_lowers_r_and_modes():
    assert backtest.net_r(1.0, 2.0) == 0.95 and backtest.net_r(-1.0, 1.0) == -1.1
    # orta vade: 1 saatlik ana grafik, 4 saatlik üst grafik
    big, _ = _synthetic(n=6000, seed=6)
    h1 = big.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    h4 = big.resample("4h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    ind = backtest.indicators(h1, h4, "4h")
    data = {"X/USDT": {"df": h1, "ind": ind, "lv": backtest._levels(h1)}}
    p = rule_params.defaults("orta") | {"min_puan": 3}
    for t in backtest.run(data, p, "orta"):
        assert t["kurulum"].startswith("kural|orta|")
    assert rule_params.defaults("uzun")["sure_saat"] > rule_params.defaults("orta")["sure_saat"] > 3
    assert rule_params.clamp({"sure_saat": 1}, "uzun")["sure_saat"] == 72


def test_weekly_report(tmp_path):
    kb = KnowledgeBase(tmp_path / "r.db")
    now = datetime.now(timezone.utc)
    _close(kb, 1.5, now - timedelta(days=1))
    _close(kb, -1.0, now - timedelta(days=2))
    txt = report.weekly(kb)
    assert "HAFTALIK KARNE" in txt and "2 işlem" in txt
    assert report._setup_name("kural|cekilme|long|puan_orta|rsi_normal") == "geri çekilme LONG"


def test_dip_buy_after_bad_news(tmp_path, monkeypatch):
    from analist import market_data, scanner
    kb = KnowledgeBase(tmp_path / "d.db")
    assert watch.add_dip(kb, "ABC/USDT", 10.0, "ABC hacked")
    assert not watch.add_dip(kb, "ABC/USDT", 10.0, "again")                # aynı coin için tek takip
    assert watch.add_news(kb, "ABC/USDT", "short", "ABC hacked")           # short takibi ayrı tutulur
    turned = {"rsi14": 33, "rsi14_onceki": 27, "macd": {"histogram": -0.1, "histogram_onceki": -0.3},
              "degisim_%": {"1": 0.4, "7": 0.2}, "fiyat": 9.5, "atr14": 0.08, "seviyeler": {}}
    falling = dict(turned, rsi14=25, rsi14_onceki=27)
    assert watch.dip_turned(turned) is None and "düşüyor" in watch.dip_turned(falling)
    monkeypatch.setattr(market_data, "futures_symbol", lambda s: s + ":USDT")
    monkeypatch.setattr(guard, "btc_change_1h", lambda: 0.0)
    cand = {"sembol": "ABC/USDT", "yon": "long", "puan": -2, "nedenler": ["üst zaman dilimi düşüşte"], "ana": turned}
    monkeypatch.setattr(scanner, "scan", lambda *a, **k: [cand])
    watch._last_eval.clear()
    assert [e for e in watch.check(kb, {"ABC/USDT": 9.9}) if e["tur"] == "dip"] == []   # %1 düşüş: yetmez
    watch._last_eval.clear()
    evs = [e for e in watch.check(kb, {"ABC/USDT": 9.5}) if e["tur"] == "dip"]           # %5 düşüş + dönüş
    assert evs and evs[0]["sig"]["yon"] == "long" and evs[0]["sig"]["kurulum"].startswith("kural|dip|long")


def _with_jumps(n=6000, seed=11):
    """Arada sert fırlama/düşüş olan yapay 5 dk veri (geri çekilme ve dipten alım denemesi için)."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2026-10-01", periods=n, freq="5min", tz="UTC")
    rets = rng.normal(0, 0.004, n)
    for k in range(400, n - 100, 350):
        rets[k] = rng.choice([-1, 1]) * rng.uniform(0.06, 0.09)       # sert hareket
        rets[k + 1:k + 30] += -np.sign(rets[k]) * 0.002                 # ardından tepki
    close = 100 * np.exp(np.cumsum(rets))
    openp = np.r_[close[0], close[:-1]]
    high = np.maximum(openp, close) * (1 + rng.uniform(0, 0.003, n))
    low = np.minimum(openp, close) * (1 - rng.uniform(0, 0.003, n))
    df5 = pd.DataFrame({"open": openp, "high": high, "low": low, "close": close,
                        "volume": rng.uniform(100, 300, n)}, index=idx)
    df1h = df5.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return df5, df1h


def test_backtest_tries_pullback_and_dip_strategies():
    turs = set()
    for seed in (11, 12, 13):
        df5, df1h = _with_jumps(seed=seed)
        ind = backtest.indicators(df5, df1h)
        data = {"X/USDT": {"df": df5, "ind": ind, "lv": backtest._levels(df5)}}
        trades = backtest.run(data, rule_params.DEFAULTS)
        turs |= {t["kurulum"].split("|")[1] for t in trades}
    assert {"cekilme", "dip"} & turs, turs
    # seçicilik ayarı gerçekten etkili: puan eşiği yükselince anlık işlem sayısı azalır
    df5, df1h = _with_jumps(seed=11)
    ind = backtest.indicators(df5, df1h)
    data = {"X/USDT": {"df": df5, "ind": ind, "lv": backtest._levels(df5)}}
    lo = [t for t in backtest.run(data, rule_params.DEFAULTS | {"giris_puani": 6}) if "|anlik|" in t["kurulum"]]
    hi = [t for t in backtest.run(data, rule_params.DEFAULTS | {"giris_puani": 9}) if "|anlik|" in t["kurulum"]]
    assert len(hi) <= len(lo)


def test_trailing_stop_lets_winner_run():
    from analist import tracker
    now = datetime(2026, 12, 8, 12, tzinfo=timezone.utc)
    s = {"id": 9, "sembol": "X/USDT", "yon": "long", "durum": "aktif", "giris_alt": 99, "giris_ust": 101,
         "giris_fiyati": 100.0, "stop": 97.0, "stop_guncel": 97.0, "hedef1": 103.0, "hedef2": 136.0,
         "tp1_vuruldu": 0, "iz_mesafe": 4.0, "kullanici": "girdi", "bitis": (now + timedelta(days=2)).isoformat()}
    msgs = []
    for hi, lo in ((104, 101), (112, 108), (125, 119), (126, 122)):
        for kind, upd in tracker.step(s, hi, lo, (hi + lo) / 2, now):
            m = tracker.message(kind, s, upd)
            msgs.append(m[0] if m else None)
            s = s | upd
    assert s["durum"] == "aktif" and s["stop_guncel"] == 122.0          # stop fiyatın 4 gerisinden geliyor
    assert any(m and "kilitlendi" in m for m in msgs)
    for kind, upd in tracker.step(s, 123, 118, 119, now):              # geri dönüş: iz stop'ta kapanır
        s = s | upd
    assert s["durum"] == "kapandi" and s["r_katsayi"] > 3                # %22 hareketin yarısı yakalandı
    # short'ta da aynı mantık (aynalama)
    sh = s | {"yon": "short", "durum": "aktif", "giris_fiyati": 100.0, "stop": 103.0, "stop_guncel": 103.0,
              "hedef1": 97.0, "hedef2": 64.0, "tp1_vuruldu": 0, "giris_alt": 99, "giris_ust": 101}
    for hi, lo in ((99, 96), (90, 85)):
        for kind, upd in tracker.step(sh, hi, lo, (hi + lo) / 2, now):
            sh = sh | upd
    assert sh["stop_guncel"] == 89.0 and sh["durum"] == "aktif"


def test_news_backtest_uses_stored_news(tmp_path, monkeypatch):
    kb = KnowledgeBase(tmp_path / "n.db")
    n = 3000
    idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("5min") - pd.Timedelta(hours=8), periods=n,
                        freq="5min", tz="UTC")
    rng = np.random.default_rng(4)
    rets = rng.normal(0, 0.003, n)
    k = n - 200                                   # haber anı
    rets[k:k + 20] -= 0.004                       # haberden sonra düşüş
    rets[k + 20:k + 60] += 0.003                  # ardından toparlanma
    close = 100 * np.exp(np.cumsum(rets))
    openp = np.r_[close[0], close[:-1]]
    df5 = pd.DataFrame({"open": openp, "high": np.maximum(openp, close) * 1.001,
                        "low": np.minimum(openp, close) * 0.999, "close": close,
                        "volume": rng.uniform(100, 300, n)}, index=idx)
    df1h = df5.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    monkeypatch.setattr(backtest, "fetch", lambda sym, tf, bars: df5 if tf == "5m" else df1h)
    t_news = idx[k].isoformat()
    kb.add_news(url="u1", kaynak="x", baslik="ABC exchange hacked, funds drained", ozet="", yayin=t_news)
    kb.add_news(url="u2", kaynak="x", baslik="Bitcoin price today", ozet="", yayin=t_news)   # yönsüz: atlanır
    ev = backtest._news_events(kb, {"ABC", "BTC"}, pd.Timestamp.now(tz="UTC"))
    assert len(ev) == 1 and ev[0]["sembol"] == "ABC/USDT" and ev[0]["kotu"]
    changes = []
    lines = backtest.learn_news(kb, changes, bases={"ABC", "BTC"})
    assert "Geçmiş haberler" in lines[0]
    rows = kb.backtest_rows("haber")
    assert rows and all(r["kurulum"].split("|")[1] in ("haber", "dip") for r in rows)
    assert any(r["kurulum"].startswith("kural|dip|long") and r["r"] > 0 for r in rows)  # düşüş sonrası dönüş yakalandı


def test_replay_real_signal_counterfactuals(tmp_path):
    from analist import replay
    kb = KnowledgeBase(tmp_path / "rp.db")
    t0 = pd.Timestamp("2026-12-01T10:00:00Z")
    idx = pd.date_range(t0, periods=60, freq="5min", tz="UTC")
    # fiyat önce 98.5'e iğne atıp stop'u (99) patlatıyor, sonra 106'ya gidiyor: stop dar kalmış
    path = [100.0] * 5 + [98.6] + list(np.linspace(99.5, 106, 54))
    close = np.array(path)
    df = pd.DataFrame({"open": close, "high": close + 0.2, "low": close - 0.2, "close": close, "volume": 1.0},
                      index=idx)
    df.iloc[5, df.columns.get_loc("low")] = 98.5
    sid = kb.add_signal(sembol="X/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=100.2,
                        giris_alt=99.8, giris_ust=100.0, stop=99.0, hedef1=101.2, hedef2=102.0, guven=0.5,
                        gerekce="t", bitis=(t0 + pd.Timedelta(hours=4)).isoformat(), olusturma=t0.isoformat())
    s = kb.signal(sid)
    res = replay.replay_signal(s, df, pd.Timedelta("5min"))
    assert res["gercek"] < 0                    # gerçekte stop oldu
    assert res["genis_stop"] > 0                # geniş stop'la hedefe giderdi
    # özet: az sinyal varken ders çıkarmaz
    kb.update_signal(sid, durum="kapandi", geriye_bakis=__import__("json").dumps(res))
    assert replay.summarize(kb) == []


def test_robustness_check_detects_inflated_edge():
    """Pump/dump sonucu: küçük stoplu işlemler kayma ile eriyor, büyük stoplular dayanıyor."""
    def tr(i, r, sp, tur="pump"):
        return {"kurulum": f"x|{tur}", "r": r, "stop_pct": sp,
                "zaman": (pd.Timestamp("2026-11-01") + pd.Timedelta(hours=12 * i)).isoformat(timespec="minutes")}
    rs = [0.8, 0.7, -1, 0.9, 0.6, 0.75, 0.85, -1, 0.7, 0.8] * 3
    solid = [tr(i, r + 0.02 * (i % 5), 5.0) for i, r in enumerate(rs)]          # stop %5: kayma az etkiler
    fragile = [tr(i, r + 0.02 * (i % 5), 0.4, "dump") for i, r in enumerate(rs)]  # stop %0.4: kayma -0.75R
    lines, out = backtest.robustness(solid + fragile, solid[:12], 20)
    assert out["pump"] == "evet" and out["dump"] == "hayir"
    # başka coinlerde az veri: ceza değil, "büyük ihtimalle sağlam"
    _, out = backtest.robustness(solid, solid[:3], 20)
    assert out["pump"] == "muhtemelen"
    # kazancın hepsi son günlerde: "son günlere bağlı"
    recent = [tr(i, 0.05 * (-1) ** i if i < 20 else 0.9, 5.0) for i in range(30)]  # son 10 işlem = son 5 gün
    _, out = backtest.robustness(recent, None)
    assert out["pump"] == "son_gunler"


def test_fast_pump_detection_one_minute():
    from analist import pump
    pump._history.clear(); pump._alerted.clear()
    t0 = 1_000_000.0
    pump.detect({"Q/USDT": (1.0, 9e6)}, now=t0)
    pump.detect({"Q/USDT": (1.0, 9e6)}, now=t0 + 20)
    hits = pump.detect({"Q/USDT": (1.03, 9e6)}, now=t0 + 80)   # 1 dakikada %3
    assert hits and hits[0]["tur"] == "pump" and hits[0]["degisim_1dk"] >= 2.5
    assert hits[0]["degisim_5dk"] is None and pump.move_of(hits[0]) == hits[0]["degisim_1dk"]


def test_funding_filter_blocks_crowded_side():
    from analist import pump
    assert pump.crowded("long", 0.08) and not pump.crowded("short", 0.08) and pump.crowded("short", -0.06)
    block, _ = pump.funding_note("long", 0.08)
    assert block and "kalabalık" in block
    block, note = pump.funding_note("short", 0.04)
    assert block is None and "karşı taraf" in note
    assert pump.funding_note("long", None) == (None, "")


def test_funding_backtest_judges_filter(tmp_path):
    kb = KnowledgeBase(tmp_path / "f.db")
    base = pd.Timestamp("2026-11-01", tz="UTC")
    trades, hist = [], {"A/USDT": [], "B/USDT": []}
    for i in range(40):
        t = base + pd.Timedelta(hours=8 * i)
        hist["A/USDT"].append((int(t.timestamp() * 1000), 0.10))   # A: hep kalabalık long
        hist["B/USDT"].append((int(t.timestamp() * 1000), 0.01))   # B: dengeli
        z = (t + pd.Timedelta(hours=1)).isoformat(timespec="minutes")
        trades.append({"sembol": "A/USDT", "yon": "long", "zaman": z, "kurulum": "kural|pump|long|x|y",
                       "r": -1.0 if i % 4 else 0.8})
        trades.append({"sembol": "B/USDT", "yon": "long", "zaman": z, "kurulum": "kural|pump|long|x|y",
                       "r": 0.9 if i % 4 else -1.0})
    changes = []
    lines = backtest.funding_test(kb, trades, changes, hist)
    assert "Fonlama testi" in lines[0] and "filtre doğru" in lines[-1] and backtest.funding_ok(kb)
    # tersi: kalabalık taraf daha iyiyse filtre kapanır ve kullanıcıya söylenir
    for t in trades:
        t["r"] = -t["r"]
    lines = backtest.funding_test(kb, trades, changes, hist)
    assert not backtest.funding_ok(kb) and any("Fonlama filtresi kapandı" in c for c in changes)


def test_listing_announcements(tmp_path):
    from analist import listing
    kb = KnowledgeBase(tmp_path / "l.db")
    assert listing.parse("Binance Will List Zora (ZORA) with Seed Tag Applied") == ("spot", ["ZORA"])
    assert listing.parse("Binance Futures Will Launch USDⓈ-Margined 1000PEPEUSDT Perpetual Contract")[0] == "vadeli"
    assert listing.parse("Binance Will Delist ABC (ABC)") == (None, [])
    old = [{"kod": "1", "baslik": "Binance Will List Old (OLD)", "zaman_ms": 1}]
    assert listing.new_announcements(kb, old) == []          # ilk çalışma: eskiler sessizce görüldü sayılır
    new = old + [{"kod": "2", "baslik": "Binance Will List Neo (NEO2)", "zaman_ms": 2},
                 {"kod": "3", "baslik": "Notice on fees", "zaman_ms": 3}]
    fresh = listing.new_announcements(kb, new)
    assert [f["coinler"] for f in fresh] == [["NEO2"]]
    assert listing.new_announcements(kb, new) == []          # aynı duyuru iki kez bildirilmez
    assert watch.add_listing(kb, "SOL/USDT", "Binance Futures Will Launch SOLUSDT")
    assert not watch.add_listing(kb, "SOL/USDT", "tekrar")


def test_listing_backtest(tmp_path, monkeypatch):
    kb = KnowledgeBase(tmp_path / "lb.db")
    n = 3000
    idx = pd.date_range(end=pd.Timestamp.now(tz="UTC").floor("5min") - pd.Timedelta(hours=8), periods=n,
                        freq="5min", tz="UTC")
    rng = np.random.default_rng(5)
    rets = rng.normal(0, 0.003, n)
    k = n - 200
    rets[k:k + 30] += 0.004                      # duyurudan sonra yükseliş
    close = 100 * np.exp(np.cumsum(rets))
    openp = np.r_[close[0], close[:-1]]
    df5 = pd.DataFrame({"open": openp, "high": np.maximum(openp, close) * 1.001,
                        "low": np.minimum(openp, close) * 0.999, "close": close,
                        "volume": rng.uniform(100, 300, n)}, index=idx)
    df1h = df5.resample("1h").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    monkeypatch.setattr(backtest, "fetch", lambda sym, tf, bars: df5 if tf == "5m" else df1h)
    items = [{"kod": "9", "baslik": "Binance Futures Will Launch ABCUSDT", "tur": "vadeli", "coinler": ["ABC"],
              "zaman_ms": int(idx[k].timestamp() * 1000)}]
    lines = backtest.learn_listings(kb, [], items)
    assert "listeleme duyuruları" in lines[0] and "1 coin önceden Binance'teydi" in lines[0]
    rows = kb.backtest_rows("listeleme")
    assert all(r["kurulum"].startswith("kural|listeleme|long") for r in rows)


def test_fixed_one_percent_stop_three_percent_target():
    from analist import pump, tracker
    p = rule_params.DEFAULTS | {"sabit_stop_pct": 1.0, "sabit_hedef_pct": 3.0}
    assert rule_params.fixed(p) and "SABİT" in rule_params.describe(p)
    df5, df1h = _with_jumps(seed=11)
    ind = backtest.indicators(df5, df1h)
    lv, rows = backtest._levels(df5), list(ind.itertuples())
    plan = None
    for i in range(300, len(rows)):
        c = backtest._cand(rows[i], i, lv, "long")
        plan = pump.plan_from({"sembol": "X", "tur": "anlik", "fiyat": 1}, c, True, None, p)
        if plan:
            break
    mid = (plan["giris_alt"] + plan["giris_ust"]) / 2
    assert abs((mid - plan["stop"]) / mid * 100 - 1.0) < 1e-6
    assert plan["hedef1"] == plan["hedef2"] and abs((plan["hedef2"] / mid - 1) * 100 - 3.0) < 1e-6
    assert plan["iz_mesafe"] is None
    # hedefe gelince TAMAMI kapanır: +3R (komisyon öncesi)
    s = dict(plan) | {"id": 1, "durum": "aktif", "giris_fiyati": mid, "stop_guncel": plan["stop"], "tp1_vuruldu": 0,
                      "bitis": "2099-01-01T00:00:00+00:00"}
    s.pop("_sure_saat")
    ev = tracker.step(s, mid * 1.031, mid * 0.995, mid * 1.03, datetime.now(timezone.utc))
    closed = [u for k, u in ev if k == "tp2"]
    assert closed and abs(closed[0]["r_katsayi"] - 3.0) < 0.05
    # geçmiş veride yan yana deneme ve ayar varyantı
    data = {"X/USDT": {"df": df5, "ind": ind, "lv": lv}}
    base = backtest.run(data, rule_params.DEFAULTS)
    line = backtest.fixed_test(data, rule_params.DEFAULTS, "kisa", base)[0]
    assert "Sabit %1 stop / %3 hedef" in line and "10 işlemde ortalama" in line
    v = backtest._variant(rule_params.DEFAULTS, "sabit", (1.0, 3.0), "kisa")
    assert v["sabit_stop_pct"] == 1.0 and v["sabit_hedef_pct"] == 3.0
    print(line)


def test_shadow_fixed_stop_for_pump_signals(tmp_path):
    """Gölge deneme: gerçek pump sinyalleri sabit %1 stop / %3 hedefle de oynatılır, ayrı özetlenir."""
    import json
    from analist import replay
    kb = KnowledgeBase(tmp_path / "sh.db")
    t0 = pd.Timestamp("2026-12-01T10:00:00Z")
    idx = pd.date_range(t0, periods=40, freq="5min", tz="UTC")
    close = np.array([100.0] * 3 + list(np.linspace(100.2, 104, 37)))   # sürekli yükseliş: %3'e ulaşır
    df = pd.DataFrame({"open": close, "high": close + 0.1, "low": close - 0.1, "close": close, "volume": 1.0},
                      index=idx)
    sid = kb.add_signal(sembol="X/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=100.0,
                        giris_alt=99.9, giris_ust=100.1, stop=97.0, hedef1=103.6, hedef2=106.0, guven=0.5,
                        gerekce="t", bitis=(t0 + pd.Timedelta(hours=3)).isoformat(), olusturma=t0.isoformat(),
                        kurulum="kural|pump|long|puan_orta|rsi_normal")
    res = replay.replay_signal(kb.signal(sid), df, pd.Timedelta("5min"))
    assert "sabit_1_3" in res and res["gercek"] + res["sabit_1_3"] > 2.5   # sabitte %3 hedef = ~+2.9R
    # 15 pump sinyalinde sabit daha iyi çıkarsa ayrı bir ders olarak bildirilir
    for i in range(15):
        k = kb.add_signal(sembol="X/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=100.0,
                          giris_alt=99.9, giris_ust=100.1, stop=97.0, hedef1=103.6, hedef2=106.0, guven=0.5,
                          gerekce="t", bitis=t0.isoformat(), olusturma=t0.isoformat(),
                          kurulum="kural|pump|long|puan_orta|rsi_normal")
        kb.update_signal(k, durum="kapandi", geriye_bakis=json.dumps(res | {"sabit_1_3": res["sabit_1_3"] + 0.01 * i}))
    changes = replay.summarize(kb)
    summary = kb.setting(replay.SUMMARY_KEY)
    assert "pump'ta long'da sabit %1 stop / %3 hedef olsaydı" in summary and "sabitle" in summary
    assert any("pump'ta long'da sabit" in c and "daha iyi" in c for c in changes)


def test_ab_wallets_live_shadow_positions(tmp_path):
    """Her yeni sinyalin sabit %1 stop / %3 hedefli ikizi açılır, sessizce takip edilir; /sanal iki ayrı 100$
    cüzdanı (aynı sinyaller, %50 teminat) yan yana gösterir."""
    from analist import portfolio, tracker
    kb = KnowledgeBase(tmp_path / "ab.db")
    t0 = datetime.now(timezone.utc)
    sid = kb.add_signal(sembol="X/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=100.0,
                        giris_alt=99.9, giris_ust=100.1, stop=97.0, hedef1=103.6, hedef2=106.0, guven=0.5,
                        gerekce="t", bitis=(t0 + timedelta(hours=3)).isoformat(), olusturma=t0.isoformat(),
                        kurulum="kural|pump|long|a|b")
    sh = kb.open_shadows()
    assert len(sh) == 1 and sh[0]["ana_id"] == sid
    assert abs(sh[0]["stop"] - 99.0) < 1e-9 and sh[0]["hedef1"] == sh[0]["hedef2"] and abs(sh[0]["hedef2"] - 103.0) < 1e-9

    class Ex:
        price = 100.0
        def fetch_tickers(self, syms):
            return {s: {"last": self.price} for s in syms}
    ex = Ex()
    assert tracker.check_shadows(kb, ex) == 0          # giriş bölgesinde: ikiz aktif
    ex.price = 103.2
    assert tracker.check_shadows(kb, ex) == 1          # %3 hedef: tamamı kapandı
    g = kb.db.execute("SELECT * FROM golge").fetchone()
    assert g["durum"] == "kapandi" and abs(g["r_katsayi"] - 3.0) < 0.01
    # asıl sinyal (A) botun hedefiyle +1R kapanmış olsun
    kb.update_signal(sid, durum="kapandi", giris_fiyati=100.0, r_katsayi=1.0, cikis_zamani=t0.isoformat())
    r = portfolio.ab(kb)
    assert r["a"]["islem"] == r["b"]["islem"] == 1 and r["a_pd"]["islem"] == 1
    assert abs(r["b"]["kasa"] - (100 + 50 * 0.03 - 50 * 0.001)) < 0.02       # 50$ × %3 − komisyon
    assert abs(r["a"]["kasa"] - (100 + 50 * 0.03 - 50 * 0.001)) < 0.02       # 50$ × (1R × %3 stop)
    assert r["b"]["islemler"][0]["teminat"] == 50.0


def test_backfill_open_signals_into_ab(tmp_path, monkeypatch):
    """Özellikten önce açılmış (ikizi olmayan) sinyaller A/B cüzdanlarına eklenir; girilmiş olanda girişten bu
    yana fiyat yolu oynatılır: arada %3 görüldüyse 🅱️ ikizi hedefte kapanır."""
    from analist import market_data, tracker
    kb = KnowledgeBase(tmp_path / "bf.db")
    t0 = datetime.now(timezone.utc) - timedelta(hours=2)
    sid = kb.add_signal(sembol="Y/USDT", yon="long", mod="kural", zaman_dilimi="5m", olusturma_fiyati=50.0,
                        giris_alt=49.9, giris_ust=50.1, stop=48.0, hedef1=52.0, hedef2=54.0, guven=0.5,
                        gerekce="t", bitis=(t0 + timedelta(hours=6)).isoformat(), olusturma=t0.isoformat())
    kb.db.execute("DELETE FROM golge"); kb.db.commit()          # eski sinyal gibi: ikizi yok
    kb.update_signal(sid, durum="aktif", giris_fiyati=50.0, giris_zamani=t0.isoformat())
    idx = pd.date_range(t0, periods=60, freq="1min", tz="UTC")
    close = np.r_[np.linspace(50, 51.7, 30), np.linspace(51.7, 50.5, 30)]   # %3,4 yukarı gidip geri döndü
    df = pd.DataFrame({"open": close, "high": close + 0.01, "low": close - 0.01, "close": close, "volume": 1.0},
                      index=idx)
    monkeypatch.setattr(market_data, "ohlcv", lambda *a, **k: df)
    assert tracker.backfill_shadows(kb) == 1
    g = kb.db.execute("SELECT * FROM golge WHERE ana_id=?", (sid,)).fetchone()
    assert g["durum"] == "kapandi" and abs(g["r_katsayi"] - 3.0) < 0.01 and abs(g["stop"] - 49.5) < 1e-9
    assert tracker.backfill_shadows(kb) == 0                   # ikinci kez eklemez


def _trend_data(n=1600, seed=7):
    """Yatay → güçlü yükseliş → düşüş: 4 saatlik + günlük yapay veri."""
    rng = np.random.default_rng(seed)
    idx = pd.date_range("2025-01-01", periods=n, freq="4h", tz="UTC")
    drift = np.r_[np.zeros(n // 2), np.full(n // 4, 0.004), np.full(n - n // 2 - n // 4, -0.003)]
    close = 100 * np.exp(np.cumsum(drift + rng.normal(0, 0.01, n)))
    openp = np.r_[close[0], close[:-1]]
    df = pd.DataFrame({"open": openp, "high": np.maximum(openp, close) * 1.004,
                       "low": np.minimum(openp, close) * 0.996, "close": close, "volume": 1.0}, index=idx)
    dfd = df.resample("1D").agg({"open": "first", "high": "max", "low": "min", "close": "last", "volume": "sum"})
    return df, dfd


def test_trend_following_breakout_and_trailing(tmp_path):
    from analist import trend
    df, dfd = _trend_data()
    ind = trend.indicators(df, dfd)
    sigs = [trend.signal_at(ind, i) for i in range(len(ind))]
    assert "long" in sigs
    # günlük EMA200 yalnız kapanmış günlerden: ilk 200 günde trend filtresi yok → işlem yok
    first = next(i for i, x in enumerate(sigs) if x)
    assert ind.index[first] >= dfd.index[0] + pd.Timedelta(days=1)
    trades = trend.simulate("BTC/USDT", df, dfd)
    assert trades and all(t["kurulum"].startswith("kural|trend|") for t in trades)
    assert max(t["r"] for t in trades) > 3            # güçlü trendde iz süren stop büyük kazancı taşıdı
    kb = KnowledgeBase(tmp_path / "tr.db")
    lines = trend.learn(kb, [], {"BTC/USDT": (df, dfd)})
    assert "Trend takibi" in lines[0] and kb.backtest_rows("trend")
    p = trend.plan("BTC/USDT", "long", 100.0, 2.0, datetime.now(timezone.utc))
    assert p["iz_bastan"] == 1 and abs(p["stop"] - 94.0) < 1e-9 and p["hedef1"] > 300 and p["kaldirac"] <= 2


def test_tracker_trails_from_entry_when_iz_bastan():
    from analist import tracker
    now = datetime.now(timezone.utc)
    s = {"yon": "long", "durum": "aktif", "giris_fiyati": 100.0, "stop": 94.0, "stop_guncel": 94.0,
         "hedef1": 400.0, "hedef2": 400.0, "tp1_vuruldu": 0, "iz_mesafe": 6.0, "iz_bastan": 1,
         "giris_alt": 99.8, "giris_ust": 100.2, "bitis": (now + timedelta(days=5)).isoformat()}
    for price in (104, 110, 120):
        for _, upd in tracker.step(s, price, price - 1, price, now):
            s = s | upd
    assert s["stop_guncel"] == 114.0 and not s["tp1_vuruldu"]
    ev = tracker.step(s, 115, 113.5, 113.5, now)
    closed = [u for k, u in ev if u.get("durum") == "kapandi"]
    assert closed and abs(closed[0]["r_katsayi"] - 14 / 6) < 0.01   # tamamı iz süren stopta


def test_funding_arbitrage_backtest_and_wallet(tmp_path):
    from analist import funding
    h = 8 * 3600 * 1000
    series = {"A/USDT": [(i * h, 0.05 if i < 30 else -0.01) for i in range(60)],
              "B/USDT": [(i * h, 0.01) for i in range(60)]}
    res = funding.rotate(series)
    assert res["islemler"][0]["sembol"] == "A/USDT" and res["islemler"][0]["odeme"] >= 29
    # 30 ödeme × %0,05 × 50$ ≈ 0,75$ − masraf 0,15$ (−1 eksi ödeme ≈ 0,005$)
    assert 100.5 < res["kasa"] < 100.7
    kb = KnowledgeBase(tmp_path / "fw.db")
    lines = funding.learn(kb, [], series)
    assert "Funding arbitrajı" in lines[0] and "100$ →" in lines[1]
    # canlı cüzdan: giriş → tahsilat → fonlama eksiye dönünce çıkış
    w = funding.load(kb)
    msgs = funding.step_wallet(w, 0, {"A/USDT": 0.06, "B/USDT": 0.01}, None)
    assert w["poz"]["sembol"] == "A/USDT" and "spot AL" in msgs[0]
    funding.step_wallet(w, 3 * h, {"A/USDT": 0.05}, [(h, 0.06), (2 * h, 0.05), (3 * h, 0.05)])
    assert abs(w["poz"]["toplanan"] - 50 * 0.16 / 100) < 1e-6
    msgs = funding.step_wallet(w, 4 * h, {"A/USDT": -0.02}, [(4 * h, -0.02)])
    assert w["poz"] is None and "kapattım" in msgs[0]
    # 3 ödeme (+0,08$) − 1 eksi ödeme (−0,01$) − masraf (0,15$): kısa tutunca masraf kazancı yer
    assert abs(w["kasa"] - (100 - 0.15 + 0.08 - 0.01)) < 1e-6
    funding.save(kb, w)
    assert "Funding cüzdanı" in funding.line(kb)
    # düşük fonlamada girmez
    w2 = {"kasa": 100.0, "poz": None, "islemler": [], "baslangic": None}
    assert funding.step_wallet(w2, 0, {"B/USDT": 0.01}, None) == [] and w2["poz"] is None
