"""Kitap okuma: kütüphanedeki kitapları bölüm bölüm okuyup uygulanabilir dersler çıkarır."""
from __future__ import annotations

import hashlib
from pathlib import Path

from pydantic import BaseModel, Field

from . import config, llm
from .knowledge import KnowledgeBase

CHUNK_CHARS = 12_000
SUPPORTED = {".pdf", ".txt", ".md"}


class Ders(BaseModel):
    kural: str = Field(description="Uygulanabilir kural, tek cümle")
    ne_zaman_gecerli: str
    ne_zaman_gecersiz: str
    kategori: str = Field(description="teknik | temel | risk_yonetimi | psikoloji | on_chain | makro | diger")


class BolumOzeti(BaseModel):
    baslik: str
    ozet: str = Field(description="3-6 cümlelik Türkçe özet")
    dersler: list[Ders]
    kavramlar: list[str]


PROMPT = """Aşağıda "{kitap}" kitabından bir bölüm var (parça {i}/{n}).
Bir kripto analisti olarak bu bölümü oku ve Türkçe olarak:
- kısa bir özet,
- piyasada doğrudan uygulanabilir dersler (en fazla 6; içerikte yoksa boş bırak — uydurma),
- anahtar kavramlar çıkar. Uzun alıntı yapma.

<bolum>
{metin}
</bolum>"""


def read_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        from pypdf import PdfReader

        return "\n".join(page.extract_text() or "" for page in PdfReader(path).pages)
    return path.read_text(encoding="utf-8", errors="ignore")


def chunks(text: str, size: int = CHUNK_CHARS) -> list[str]:
    paras, out, cur = text.split("\n\n"), [], ""
    for p in paras:
        if len(cur) + len(p) > size and cur:
            out.append(cur)
            cur = ""
        cur += p + "\n\n"
        while len(cur) > size:  # paragrafsız dev metinler için sert bölme
            out.append(cur[:size])
            cur = cur[size:]
    if cur.strip():
        out.append(cur)
    return out


def read_book(path: Path, kb: KnowledgeBase) -> int:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if kb.book_read(digest):
        print(f"[kitap] zaten okundu: {path.name}")
        return 0
    parts = chunks(read_text(path))
    if not parts:
        print(f"[kitap] metin çıkarılamadı (taranmış PDF olabilir): {path.name}")
        return 0
    lessons = 0
    for i, part in enumerate(parts, 1):
        resp = llm.client().beta.messages.parse(
            max_tokens=8000,
            messages=[{"role": "user", "content": PROMPT.format(kitap=path.stem, i=i, n=len(parts), metin=part)}],
            output_format=BolumOzeti,
            **llm.common(effort="medium", model=config.BOOK_MODEL),
        )
        try:
            llm.check(resp)
        except RuntimeError as exc:  # tek bölüm reddedildi/kesildi: kitabın kalanına devam et
            print(f"[kitap] {path.name} bölüm {i}/{len(parts)} atlandı: {exc}")
            continue
        b: BolumOzeti = resp.parsed_output
        kb.add_note(
            "kitap_ozeti", f"{b.ozet}\nKavramlar: {', '.join(b.kavramlar)}",
            baslik=f"{path.stem} — {b.baslik}", kaynak=path.stem,
        )
        for d in b.dersler:
            kb.add_note(
                "kitap_dersi",
                f"[{d.kategori}] {d.kural}\nGeçerli: {d.ne_zaman_gecerli}\nGeçersiz: {d.ne_zaman_gecersiz}",
                baslik=d.kural[:120], kaynak=path.stem,
            )
            lessons += 1
        print(f"[kitap] {path.name} {i}/{len(parts)} — {len(b.dersler)} ders")
    kb.mark_book(digest, path.name, len(parts))
    return lessons


def read_library(kb: KnowledgeBase, folder: Path = config.LIBRARY_DIR) -> int:
    total = 0
    for path in sorted(folder.rglob("*")):
        if path.suffix.lower() in SUPPORTED and path.name.lower() != "readme.md":
            total += read_book(path, kb)
    return total
