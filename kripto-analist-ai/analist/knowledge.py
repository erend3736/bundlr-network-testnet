"""Bilgi tabanı: SQLite + FTS5. Kitap dersleri, haberler, tahminler, playbook, raporlar."""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS notlar (
    id INTEGER PRIMARY KEY,
    tur TEXT NOT NULL,            -- kitap_dersi | kitap_ozeti | hata_dersi | rapor
    kaynak TEXT,                  -- kitap adı / tahmin id / sembol
    baslik TEXT,
    icerik TEXT NOT NULL,
    olusturma TEXT NOT NULL
);
CREATE VIRTUAL TABLE IF NOT EXISTS notlar_fts USING fts5(
    baslik, icerik, kaynak, content='notlar', content_rowid='id', tokenize='unicode61 remove_diacritics 2'
);
CREATE TRIGGER IF NOT EXISTS notlar_ai AFTER INSERT ON notlar BEGIN
    INSERT INTO notlar_fts(rowid, baslik, icerik, kaynak) VALUES (new.id, new.baslik, new.icerik, new.kaynak);
END;

CREATE TABLE IF NOT EXISTS haberler (
    url TEXT PRIMARY KEY,
    kaynak TEXT, baslik TEXT, ozet TEXT, yayin TEXT, alinma TEXT
);

CREATE TABLE IF NOT EXISTS okunan_kitaplar (
    hash TEXT PRIMARY KEY, dosya TEXT, okunma TEXT, bolum_sayisi INTEGER
);

CREATE TABLE IF NOT EXISTS tahminler (
    id INTEGER PRIMARY KEY,
    sembol TEXT NOT NULL,
    olusturma TEXT NOT NULL,
    bitis TEXT NOT NULL,
    giris_fiyati REAL NOT NULL,
    yon TEXT NOT NULL,            -- yukari | asagi | yatay
    hedef REAL,
    gecersizlik REAL,
    guven REAL NOT NULL,          -- 0-1 arası olasılık
    gerekce TEXT NOT NULL,
    durum TEXT NOT NULL DEFAULT 'acik',   -- acik | degerlendirildi
    sonuc TEXT                     -- JSON
);

-- Al-sat sinyalleri: bekliyor -> aktif -> kapandi (veya iptal)
CREATE TABLE IF NOT EXISTS sinyaller (
    id INTEGER PRIMARY KEY,
    sembol TEXT NOT NULL,
    yon TEXT NOT NULL DEFAULT 'long',  -- long (alım) | short (açığa satış)
    kaldirac REAL NOT NULL DEFAULT 1,  -- önerilen kaldıraç (1-5x)
    kurulum TEXT,                 -- kurulum türü anahtarı (öğrenme istatistiği için)
    mod TEXT NOT NULL,            -- kisa | orta | uzun
    zaman_dilimi TEXT NOT NULL,   -- sinyalin kurulduğu ana zaman dilimi
    olusturma TEXT NOT NULL,
    bitis TEXT NOT NULL,          -- bu saate kadar girilmezse iptal, girildiyse piyasadan kapat
    olusturma_fiyati REAL NOT NULL,
    giris_alt REAL NOT NULL,
    giris_ust REAL NOT NULL,
    stop REAL NOT NULL,
    stop_guncel REAL NOT NULL,    -- TP1 sonrası girişe (başa baş) çekilir
    hedef1 REAL NOT NULL,
    hedef2 REAL NOT NULL,
    guven REAL NOT NULL,
    gerekce TEXT NOT NULL,
    durum TEXT NOT NULL DEFAULT 'bekliyor',  -- bekliyor | aktif | kapandi | iptal
    giris_fiyati REAL,
    giris_zamani TEXT,
    tp1_vuruldu INTEGER NOT NULL DEFAULT 0,
    cikis_fiyati REAL,
    cikis_zamani TEXT,
    sonuc TEXT,                   -- hedef2 | tp1_basabas | stop | sure_doldu | girilmedi
    r_katsayi REAL,               -- kazanç / başlangıç riski (R)
    ders_alindi INTEGER NOT NULL DEFAULT 0,
    kullanici TEXT,               -- NULL (cevap yok) | girdi | girmedi
    kullanici_giris REAL,         -- kullanıcının gerçek giriş fiyatı
    kullanici_cikis REAL
);

-- Claude analiz kayıtları: aynı coine kısa sürede tekrar bakmamak ve günlük sınır için
CREATE TABLE IF NOT EXISTS analizler (
    id INTEGER PRIMARY KEY,
    sembol TEXT NOT NULL,
    tetik TEXT NOT NULL,          -- tarama | anlik | haber | kullanici
    zaman TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ayarlar (
    anahtar TEXT PRIMARY KEY,
    deger TEXT NOT NULL,
    zaman TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS gecmis_deneme (   -- geçmiş veride (backtest) simüle edilen işlemler; son koşu
    id INTEGER PRIMARY KEY,
    sembol TEXT, yon TEXT, zaman TEXT, saat INTEGER, r REAL, kurulum TEXT, puan REAL, btc_1s REAL, sonuc TEXT,
    mod TEXT NOT NULL DEFAULT 'kisa'   -- r: komisyon düşülmüş (net) R
);
CREATE TABLE IF NOT EXISTS izlemeler (       -- geri çekilme / haber sonrası teyit bekleyen fırsatlar
    id INTEGER PRIMARY KEY,
    sembol TEXT NOT NULL, yon TEXT NOT NULL, tur TEXT NOT NULL,  -- tur: cekilme | haber
    alt REAL, ust REAL, neden TEXT, olusturma TEXT NOT NULL, bitis TEXT NOT NULL,
    durum TEXT NOT NULL DEFAULT 'bekliyor'                         -- bekliyor | tetiklendi | vazgecildi | bitti
);
CREATE TABLE IF NOT EXISTS golge (          -- B cüzdanı: her sinyalin sabit %1 stop / %3 hedefli canlı ikizi
    id INTEGER PRIMARY KEY, ana_id INTEGER NOT NULL, sembol TEXT NOT NULL, yon TEXT NOT NULL DEFAULT 'long',
    kurulum TEXT, kaldirac REAL NOT NULL DEFAULT 1, olusturma TEXT NOT NULL, bitis TEXT NOT NULL,
    giris_alt REAL, giris_ust REAL, stop REAL, stop_guncel REAL, hedef1 REAL, hedef2 REAL, iz_mesafe REAL,
    tp1_vuruldu INTEGER NOT NULL DEFAULT 0, durum TEXT NOT NULL DEFAULT 'bekliyor',
    giris_fiyati REAL, giris_zamani TEXT, cikis_fiyati REAL, cikis_zamani TEXT, sonuc TEXT, r_katsayi REAL
);
CREATE TABLE IF NOT EXISTS playbook (
    surum INTEGER PRIMARY KEY,
    icerik TEXT NOT NULL,
    olusturma TEXT NOT NULL
);
"""

DEFAULT_PLAYBOOK = """# Çalışma Kitabı (başlangıç sürümü)
1. Önce büyük zaman dilimindeki trendi belirle; küçük zaman dilimi sinyallerini ona göre tart.
2. Her tahminin ölçülebilir bir hedefi ve geçersizlik (stop) seviyesi olsun; ödül/risk < 1.5 ise sinyal verme, "bekle" de.
3. Stop'u rastgele yüzdeye değil, yapının (son dip/destek) biraz altına ve ATR'ye göre koy.
4. Kısa vadede (1m-15m) gürültü yüksektir: yalnız üst zaman dilimiyle aynı yöndeki kurulumlara gir.
5. Haber akışı ile fiyat hareketi çelişiyorsa güveni düşür.
6. Düşük likidite saatlerinde ve büyük makro veri öncesinde kırılımlara temkinli yaklaş.
7. Az ama kaliteli sinyal ver: emin olmadığında hiç sinyal vermemek de doğru bir karardır.
8. Güven değerini kalibre tut: 0.5 = yazı tura, 0.7 üzerini yalnız çok güçlü uyumda kullan.
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class KnowledgeBase:
    def __init__(self, path: Path | str = config.DB_PATH):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self._migrate()
        if self.playbook() is None:
            self.save_playbook(DEFAULT_PLAYBOOK)

    def _migrate(self) -> None:
        """Eski veritabanlarına yeni sütunları ekle (sunucudaki mevcut veri korunur)."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(sinyaller)")}
        for name, ddl in (("yon", "TEXT NOT NULL DEFAULT 'long'"), ("kullanici", "TEXT"),
                          ("kullanici_giris", "REAL"), ("kullanici_cikis", "REAL"),
                          ("kaldirac", "REAL NOT NULL DEFAULT 1"), ("kurulum", "TEXT"),
                          ("stop_sonrasi", "TEXT"), ("iz_mesafe", "REAL"),
                          ("geriye_bakis", "TEXT"), ("fonlama", "REAL"),
                          ("iz_bastan", "INTEGER NOT NULL DEFAULT 0")):
            if name not in cols:
                self.db.execute(f"ALTER TABLE sinyaller ADD COLUMN {name} {ddl}")
        bt_cols = {r["name"] for r in self.db.execute("PRAGMA table_info(gecmis_deneme)")}
        if "mod" not in bt_cols:  # önceki sürümün denemeleri komisyonsuzdu: sil, yeniden denenecek
            self.db.execute("DELETE FROM gecmis_deneme")
            self.db.execute("ALTER TABLE gecmis_deneme ADD COLUMN mod TEXT NOT NULL DEFAULT 'kisa'")
            self.db.execute("DELETE FROM ayarlar WHERE anahtar='gecmis_deneme_son'")
        self.db.commit()

    # ---- analiz sayacı ----
    def log_analysis(self, sembol: str, tetik: str, zaman: str | None = None) -> None:
        """Bir Claude incelemesinde incelenen her coin; aynı incelemedeki coinler aynı 'zaman'ı paylaşır."""
        self.db.execute("INSERT INTO analizler(sembol, tetik, zaman) VALUES (?,?,?)", (sembol, tetik, zaman or now_iso()))
        self.db.commit()

    def calls_since(self, since_iso: str, tetikler: tuple[str, ...] = ("anlik", "haber", "pump")) -> int:
        """Otomatik Claude incelemesi sayısı (kaç coin incelendiğinden bağımsız; günlük sınır için)."""
        q = ",".join("?" * len(tetikler))
        return self.db.execute(f"SELECT COUNT(DISTINCT zaman) FROM analizler WHERE zaman >= ? AND tetik IN ({q})",
                               [since_iso, *tetikler]).fetchone()[0]

    def analyses_since(self, since_iso: str, sembol: str | None = None) -> int:
        sql, args = "SELECT COUNT(*) FROM analizler WHERE zaman >= ?", [since_iso]
        if sembol:
            sql += " AND sembol = ?"
            args.append(sembol)
        return self.db.execute(sql, args).fetchone()[0]

    # ---- notlar ----
    def add_note(self, tur: str, icerik: str, baslik: str = "", kaynak: str = "") -> int:
        cur = self.db.execute(
            "INSERT INTO notlar(tur, kaynak, baslik, icerik, olusturma) VALUES (?,?,?,?,?)",
            (tur, kaynak, baslik, icerik, now_iso()),
        )
        self.db.commit()
        return cur.lastrowid

    def search(self, query: str, limit: int = 8, tur: str | None = None) -> list[dict]:
        # Kullanıcı/ajan sorgusunu güvenli FTS ifadesine çevir: kelimeleri OR ile bağla
        terms = [t for t in "".join(ch if ch.isalnum() else " " for ch in query).split() if len(t) > 1]
        if not terms:
            return []
        # Önek eşleşmesi: Türkçe ekleri yakalar ("kırılım" → "kırılımı")
        fts = " OR ".join(f'"{t}"*' for t in terms)
        sql = (
            "SELECT n.id, n.tur, n.kaynak, n.baslik, n.icerik, n.olusturma FROM notlar_fts f "
            "JOIN notlar n ON n.id = f.rowid WHERE notlar_fts MATCH ?"
        )
        args: list = [fts]
        if tur:
            sql += " AND n.tur = ?"
            args.append(tur)
        sql += " ORDER BY bm25(notlar_fts) LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(sql, args)]

    # ---- haberler ----
    def add_news(self, url: str, kaynak: str, baslik: str, ozet: str, yayin: str) -> bool:
        cur = self.db.execute(
            "INSERT OR IGNORE INTO haberler(url, kaynak, baslik, ozet, yayin, alinma) VALUES (?,?,?,?,?,?)",
            (url, kaynak, baslik, ozet, yayin, now_iso()),
        )
        self.db.commit()
        return cur.rowcount > 0

    def recent_news(self, limit: int = 30, keyword: str | None = None) -> list[dict]:
        sql = "SELECT kaynak, baslik, ozet, yayin, url FROM haberler"
        args: list = []
        if keyword:
            sql += " WHERE baslik LIKE ? OR ozet LIKE ?"
            args += [f"%{keyword}%", f"%{keyword}%"]
        sql += " ORDER BY alinma DESC, yayin DESC LIMIT ?"
        args.append(limit)
        return [dict(r) for r in self.db.execute(sql, args)]

    # ---- kitaplar ----
    def book_read(self, digest: str) -> bool:
        return self.db.execute("SELECT 1 FROM okunan_kitaplar WHERE hash=?", (digest,)).fetchone() is not None

    def mark_book(self, digest: str, dosya: str, bolum: int) -> None:
        self.db.execute(
            "INSERT OR REPLACE INTO okunan_kitaplar VALUES (?,?,?,?)", (digest, dosya, now_iso(), bolum)
        )
        self.db.commit()

    # ---- tahminler ----
    def add_prediction(self, **p) -> int:
        cur = self.db.execute(
            "INSERT INTO tahminler(sembol, olusturma, bitis, giris_fiyati, yon, hedef, gecersizlik, guven, gerekce)"
            " VALUES (:sembol, :olusturma, :bitis, :giris_fiyati, :yon, :hedef, :gecersizlik, :guven, :gerekce)",
            {"olusturma": now_iso(), **p},
        )
        self.db.commit()
        return cur.lastrowid

    def due_predictions(self) -> list[dict]:
        return [
            dict(r)
            for r in self.db.execute(
                "SELECT * FROM tahminler WHERE durum='acik' AND bitis <= ?", (now_iso(),)
            )
        ]

    def close_prediction(self, pid: int, sonuc: dict) -> None:
        self.db.execute(
            "UPDATE tahminler SET durum='degerlendirildi', sonuc=? WHERE id=?",
            (json.dumps(sonuc, ensure_ascii=False), pid),
        )
        self.db.commit()

    def setup_rs(self, kurulum: str) -> tuple[list[float], list[float]]:
        """(canlı R'ler, geçmiş veri denemesi R'leri) — olasılık hesabı için ham sonuçlar."""
        live = [r[0] for r in self.db.execute(
            "SELECT r_katsayi FROM sinyaller WHERE durum='kapandi' AND r_katsayi IS NOT NULL AND kurulum=?", (kurulum,))]
        bt = [r[0] for r in self.db.execute("SELECT r FROM gecmis_deneme WHERE kurulum=?", (kurulum,))]
        return live, bt

    def replace_backtest(self, trades: list[dict], mod: str = "kisa") -> None:
        self.db.execute("DELETE FROM gecmis_deneme WHERE mod=?", (mod,))
        self.db.executemany(
            "INSERT INTO gecmis_deneme (sembol, yon, zaman, saat, r, kurulum, puan, btc_1s, sonuc, mod) "
            "VALUES (:sembol, :yon, :zaman, :saat, :r, :kurulum, :puan, :btc_1s, :sonuc, :mod)",
            [t | {"mod": mod} for t in trades])
        self.db.commit()

    def backtest_rows(self, mod: str | None = None) -> list[dict]:
        if mod:
            return [dict(r) for r in self.db.execute("SELECT * FROM gecmis_deneme WHERE mod=?", (mod,))]
        return [dict(r) for r in self.db.execute("SELECT * FROM gecmis_deneme")]

    def add_watch(self, **w) -> int:
        w.setdefault("olusturma", now_iso())
        cols = ", ".join(w)
        cur = self.db.execute(f"INSERT INTO izlemeler ({cols}) VALUES ({', '.join('?' * len(w))})", tuple(w.values()))
        self.db.commit()
        return cur.lastrowid

    def open_watches(self) -> list[dict]:
        return [dict(r) for r in self.db.execute("SELECT * FROM izlemeler WHERE durum='bekliyor' ORDER BY id")]

    def update_watch(self, wid: int, **f) -> None:
        self.db.execute(f"UPDATE izlemeler SET {', '.join(f'{k}=?' for k in f)} WHERE id=?", (*f.values(), wid))
        self.db.commit()

    def setup_stats(self, kurulum: str | None = None) -> dict | list[dict]:
        """Kurulum türüne göre kapanan sinyal sonuçları (ücretsiz öğrenme). kurulum verilirse tek sözlük."""
        sql = ("SELECT kurulum, COUNT(*) n, AVG(r_katsayi) ort_r, SUM(r_katsayi > 0) kazanan FROM sinyaller "
               "WHERE durum='kapandi' AND kurulum IS NOT NULL")
        if kurulum:
            r = self.db.execute(sql + " AND kurulum=?", (kurulum,)).fetchone()
            live, bt = self.setup_rs(kurulum)
            return {"n": r["n"] or 0, "ort_r": round(r["ort_r"] or 0, 2), "kazanan": r["kazanan"] or 0,
                    "rs": live, "gecmis_rs": bt}
        rows = self.db.execute(sql + " GROUP BY kurulum ORDER BY n DESC").fetchall()
        return [{"kurulum": r["kurulum"], "n": r["n"], "ort_r": round(r["ort_r"] or 0, 2), "kazanan": r["kazanan"]}
                for r in rows]

    def learned_summary(self) -> dict:
        """Botun şimdiye kadar biriktirdiği bilgi (ücretsiz, /ogrendiklerim için)."""
        c = lambda q, *a: self.db.execute(q, a).fetchone()[0]  # noqa: E731
        return {
            "kitap": c("SELECT COUNT(*) FROM okunan_kitaplar"),
            "kitap_dersi": c("SELECT COUNT(*) FROM notlar WHERE tur='kitap_dersi'"),
            "hata_dersi": c("SELECT COUNT(*) FROM notlar WHERE tur='hata_dersi'"),
            "ayar_degisikligi": c("SELECT COUNT(*) FROM notlar WHERE tur='ayar_degisikligi'"),
            "stop_incelemesi": c("SELECT COUNT(*) FROM sinyaller WHERE stop_sonrasi IS NOT NULL"),
            "rapor": c("SELECT COUNT(*) FROM notlar WHERE tur='rapor'"),
            "haber": c("SELECT COUNT(*) FROM haberler"),
            "kapanan_sinyal": c("SELECT COUNT(*) FROM sinyaller WHERE durum='kapandi'"),
            "acik_sinyal": c("SELECT COUNT(*) FROM sinyaller WHERE durum IN ('bekliyor','aktif')"),
        }

    def stats(self) -> dict:
        rows = [
            json.loads(r["sonuc"]) | {"guven": r["guven"]}
            for r in self.db.execute("SELECT sonuc, guven FROM tahminler WHERE durum='degerlendirildi'")
        ]
        if not rows:
            return {"degerlendirilen": 0}
        hits = [1.0 if r["yon_dogru"] else 0.0 for r in rows]
        brier = sum((r["guven"] - h) ** 2 for r, h in zip(rows, hits)) / len(rows)
        return {
            "degerlendirilen": len(rows),
            "yon_isabeti_%": round(100 * sum(hits) / len(rows), 1),
            "hedef_once_%": round(100 * sum(r["sonuc"] == "hedef" for r in rows) / len(rows), 1),
            "stop_once_%": round(100 * sum(r["sonuc"] == "gecersiz" for r in rows) / len(rows), 1),
            "brier_skoru": round(brier, 4),  # 0 en iyi, 0.25 = yazı tura
        }

    # ---- sinyaller ----
    def add_signal(self, **s) -> int:
        cur = self.db.execute(
            "INSERT INTO sinyaller(sembol, yon, mod, zaman_dilimi, olusturma, bitis, olusturma_fiyati, giris_alt,"
            " giris_ust, stop, stop_guncel, hedef1, hedef2, guven, gerekce, kaldirac, kurulum, iz_mesafe, fonlama, iz_bastan) VALUES (:sembol,"
            " :yon, :mod, :zaman_dilimi, :olusturma, :bitis, :olusturma_fiyati, :giris_alt, :giris_ust, :stop, :stop,"
            " :hedef1, :hedef2, :guven, :gerekce, :kaldirac, :kurulum, :iz_mesafe, :fonlama, :iz_bastan)",
            {"olusturma": now_iso(), "yon": "long", "kaldirac": 1, "kurulum": None, "iz_mesafe": None,
             "fonlama": None, "iz_bastan": 0, **s},
        )
        self.db.commit()
        try:
            self._add_shadow(cur.lastrowid)
        except Exception:
            pass  # ikiz açılamazsa asıl sinyal etkilenmesin
        return cur.lastrowid

    # ---- B cüzdanı: sabit %1 stop / %3 hedefli ikiz pozisyonlar (sessiz, mesaj atmaz) ----
    SHADOW_STOP_PCT, SHADOW_TARGET_PCT = 1.0, 3.0

    def _add_shadow(self, sid: int) -> None:
        s = self.signal(sid)
        if not s or s.get("giris_alt") is None or s.get("giris_ust") is None:
            return
        mid = (s["giris_alt"] + s["giris_ust"]) / 2
        sign = -1 if s.get("yon") == "short" else 1
        stop = mid * (1 - sign * self.SHADOW_STOP_PCT / 100)
        tgt = mid * (1 + sign * self.SHADOW_TARGET_PCT / 100)
        self.db.execute(
            "INSERT INTO golge(ana_id, sembol, yon, kurulum, kaldirac, olusturma, bitis, giris_alt, giris_ust, stop,"
            " stop_guncel, hedef1, hedef2) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (sid, s["sembol"], s.get("yon") or "long", s.get("kurulum"), s.get("kaldirac") or 1, s["olusturma"],
             s["bitis"], s["giris_alt"], s["giris_ust"], stop, stop, tgt, tgt))
        self.db.commit()

    def add_missing_shadows(self) -> list[int]:
        """Açık olup ikizi olmayan sinyallere ikiz aç. Zaten girilmiş (aktif) sinyalin ikizi aynı giriş fiyatından
        aktif başlar; stop/hedef o fiyata göre %1/%3. Açılan ikizlerin id'lerini döner (geçmiş yolu tracker işler)."""
        made = []
        for s in self.open_signals():
            if self.db.execute("SELECT 1 FROM golge WHERE ana_id=?", (s["id"],)).fetchone():
                continue
            self._add_shadow(s["id"])
            gid = self.db.execute("SELECT MAX(id) FROM golge WHERE ana_id=?", (s["id"],)).fetchone()[0]
            if gid is None:
                continue
            if s["durum"] == "aktif" and s.get("giris_fiyati"):
                e, sign = float(s["giris_fiyati"]), (-1 if s.get("yon") == "short" else 1)
                stop, tgt = e * (1 - sign * self.SHADOW_STOP_PCT / 100), e * (1 + sign * self.SHADOW_TARGET_PCT / 100)
                self.update_shadow(gid, durum="aktif", giris_fiyati=e, giris_zamani=s.get("giris_zamani"),
                                   stop=stop, stop_guncel=stop, hedef1=tgt, hedef2=tgt)
            made.append(gid)
        return made

    def open_shadows(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM golge WHERE durum IN ('bekliyor','aktif') ORDER BY id")]

    def update_shadow(self, gid: int, **fields) -> None:
        cols = ", ".join(f"{k}=:{k}" for k in fields)
        self.db.execute(f"UPDATE golge SET {cols} WHERE id=:id", {"id": gid, **fields})
        self.db.commit()

    def ab_rows(self) -> tuple[list[dict], list[dict]]:
        """(A: ikizi olan asıl sinyaller, B: ikizler). Karşılaştırma yalnız ikizi olan sinyallerle yapılır."""
        a = [dict(r) for r in self.db.execute(
            "SELECT s.* FROM sinyaller s WHERE s.id IN (SELECT ana_id FROM golge) ORDER BY s.id")]
        b = [dict(r) for r in self.db.execute("SELECT * FROM golge ORDER BY id")]
        return a, b

    def signal(self, sid: int) -> dict | None:
        r = self.db.execute("SELECT * FROM sinyaller WHERE id=?", (sid,)).fetchone()
        return dict(r) if r else None

    def open_signals(self) -> list[dict]:
        return [dict(r) for r in self.db.execute(
            "SELECT * FROM sinyaller WHERE durum IN ('bekliyor','aktif') ORDER BY id")]

    def update_signal(self, sid: int, **fields) -> None:
        cols = ", ".join(f"{k}=:{k}" for k in fields)
        self.db.execute(f"UPDATE sinyaller SET {cols} WHERE id=:id", {"id": sid, **fields})
        self.db.commit()

    def signal_stats(self) -> dict:
        rows = [dict(r) for r in self.db.execute(
            "SELECT mod, yon, sonuc, r_katsayi, kullanici FROM sinyaller WHERE durum='kapandi'")]
        iptal = self.db.execute("SELECT COUNT(*) FROM sinyaller WHERE durum='iptal'").fetchone()[0]
        if not rows:
            return {"kapanan_sinyal": 0, "girilmeden_iptal": iptal}

        def summary(rs):
            wins = [r for r in rs if (r["r_katsayi"] or 0) > 0]
            return {
                "adet": len(rs),
                "kazanma_%": round(100 * len(wins) / len(rs), 1),
                "ortalama_R": round(sum(r["r_katsayi"] or 0 for r in rs) / len(rs), 2),
                "toplam_R": round(sum(r["r_katsayi"] or 0 for r in rs), 2),
            }

        out = {"kapanan_sinyal": len(rows), "girilmeden_iptal": iptal, "genel": summary(rows)}
        for mod in sorted({r["mod"] for r in rows}):
            out[mod] = summary([r for r in rows if r["mod"] == mod])
        for yon in ("long", "short"):
            sub_rows = [r for r in rows if r["yon"] == yon]
            if sub_rows:
                out[yon] = summary(sub_rows)
        mine = [r for r in rows if r["kullanici"] == "girdi"]
        if mine:
            out["senin_islemlerin"] = summary(mine)
        return out

    # ---- ayarlar (öğrenilen parametreler) ----
    def setting(self, key: str) -> str | None:
        r = self.db.execute("SELECT deger FROM ayarlar WHERE anahtar=?", (key,)).fetchone()
        return r[0] if r else None

    def setting_time(self, key: str) -> str | None:
        r = self.db.execute("SELECT zaman FROM ayarlar WHERE anahtar=?", (key,)).fetchone()
        return r[0] if r else None

    def set_setting(self, key: str, value: str) -> None:
        self.db.execute("INSERT INTO ayarlar(anahtar, deger, zaman) VALUES (?,?,?) "
                        "ON CONFLICT(anahtar) DO UPDATE SET deger=excluded.deger, zaman=excluded.zaman",
                        (key, value, now_iso()))
        self.db.commit()

    # ---- playbook ----
    def playbook(self) -> str | None:
        r = self.db.execute("SELECT icerik FROM playbook ORDER BY surum DESC LIMIT 1").fetchone()
        return r["icerik"] if r else None

    def save_playbook(self, icerik: str) -> int:
        cur = self.db.execute("INSERT INTO playbook(icerik, olusturma) VALUES (?,?)", (icerik, now_iso()))
        self.db.commit()
        return cur.lastrowid
