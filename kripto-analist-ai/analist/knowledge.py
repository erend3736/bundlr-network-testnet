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

CREATE TABLE IF NOT EXISTS playbook (
    surum INTEGER PRIMARY KEY,
    icerik TEXT NOT NULL,
    olusturma TEXT NOT NULL
);
"""

DEFAULT_PLAYBOOK = """# Çalışma Kitabı (başlangıç sürümü)
1. Önce büyük zaman dilimindeki trendi belirle; küçük zaman dilimi sinyallerini ona göre tart.
2. Her tahminin ölçülebilir bir hedefi ve geçersizlik (stop) seviyesi olsun; risk/ödül < 1.5 ise tahmin yerine "bekle" de.
3. Haber akışı ile fiyat hareketi çelişiyorsa güveni düşür.
4. Düşük likidite saatlerinde ve büyük makro veri öncesinde kırılımlara temkinli yaklaş.
5. Güven değerini kalibre tut: 0.5 = yazı tura, 0.7 üzerini yalnız çok güçlü uyumda kullan.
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
        if self.playbook() is None:
            self.save_playbook(DEFAULT_PLAYBOOK)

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

    # ---- playbook ----
    def playbook(self) -> str | None:
        r = self.db.execute("SELECT icerik FROM playbook ORDER BY surum DESC LIMIT 1").fetchone()
        return r["icerik"] if r else None

    def save_playbook(self, icerik: str) -> int:
        cur = self.db.execute("INSERT INTO playbook(icerik, olusturma) VALUES (?,?)", (icerik, now_iso()))
        self.db.commit()
        return cur.lastrowid
