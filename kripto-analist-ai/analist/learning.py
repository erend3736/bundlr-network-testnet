"""Kendini geliştirme döngüsü: tahminleri puanla, hatalardan ders çıkar, playbook'u güncelle."""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from datetime import datetime

import pandas as pd
from pydantic import BaseModel, Field

from . import config, llm, market_data
from .knowledge import KnowledgeBase


def score(pred: dict, path: pd.DataFrame) -> dict:
    """Saatlik fiyat yoluna göre tahmini puanla: hedef mi, geçersizlik mi önce görüldü?"""
    giris, yon = pred["giris_fiyati"], pred["yon"]
    hedef, stop = pred["hedef"], pred["gecersizlik"]
    sonuc = "sure_doldu"
    for _, row in path.iterrows():
        if yon == "yukari":
            hit_stop, hit_target = row["low"] <= stop, row["high"] >= hedef
        elif yon == "asagi":
            hit_stop, hit_target = row["high"] >= stop, row["low"] <= hedef
        else:
            break
        if hit_stop:  # aynı mumda ikisi de olduysa temkinli davran: stop say
            sonuc = "gecersiz"
            break
        if hit_target:
            sonuc = "hedef"
            break
    kapanis = float(path["close"].iloc[-1]) if len(path) else giris
    degisim = (kapanis / giris - 1) * 100
    if yon == "yukari":
        yon_dogru = sonuc == "hedef" or (sonuc == "sure_doldu" and degisim > 0)
    elif yon == "asagi":
        yon_dogru = sonuc == "hedef" or (sonuc == "sure_doldu" and degisim < 0)
    else:  # yatay: ±%2 bandında kaldıysa doğru
        yon_dogru = abs(degisim) <= 2
    return {
        "sonuc": sonuc if yon != "yatay" else "yatay",
        "yon_dogru": bool(yon_dogru),
        "kapanis": kapanis,
        "degisim_%": round(degisim, 2),
        "en_yuksek": float(path["high"].max()) if len(path) else None,
        "en_dusuk": float(path["low"].min()) if len(path) else None,
    }


class HataDersi(BaseModel):
    ne_oldu: str
    neden: str = Field(description="Tahmin anındaki gerekçe ile gerçekleşen arasındaki fark")
    ders: str = Field(description="Gelecek analizlerde uygulanacak tek cümlelik kural")
    guven_ayari: str = Field(description="Benzer durumda güven nasıl ayarlanmalı")


def learn_all(kb: KnowledgeBase) -> int:
    """Tahminleri puanla + kapanan sinyallerden ders çıkar; yeni ders varsa playbook'u güncelle."""
    n = evaluate_due(kb) + learn_from_signals(kb)
    if n:
        update_playbook(kb)
    return n


def evaluate_due(kb: KnowledgeBase) -> int:
    done = 0
    for p in kb.due_predictions():
        path = market_data.price_path(p["sembol"], datetime.fromisoformat(p["olusturma"]), datetime.fromisoformat(p["bitis"]))
        result = score(p, path)
        kb.close_prediction(p["id"], result)
        resp = llm.client().beta.messages.parse(
            max_tokens=4000,
            messages=[{
                "role": "user",
                "content": (
                    "Geçmişte yaptığın bir kripto tahmininin sonucunu değerlendir ve Türkçe ders çıkar. "
                    "Tahmin doğru çıktıysa şans mı beceri mi olduğunu da sorgula.\n\n"
                    f"Tahmin: {json.dumps({k: p[k] for k in ('sembol','olusturma','bitis','giris_fiyati','yon','hedef','gecersizlik','guven','gerekce')}, ensure_ascii=False)}\n"
                    f"Gerçekleşen: {json.dumps(result, ensure_ascii=False)}"
                ),
            }],
            output_format=HataDersi,
            **llm.common(effort="medium"),
        )
        llm.check(resp)
        h: HataDersi = resp.parsed_output
        kb.add_note(
            "hata_dersi",
            f"Sonuç: {'DOĞRU' if result['yon_dogru'] else 'YANLIŞ'} ({result['sonuc']})\n"
            f"Ne oldu: {h.ne_oldu}\nNeden: {h.neden}\nDers: {h.ders}\nGüven ayarı: {h.guven_ayari}",
            baslik=h.ders[:120], kaynak=f"tahmin#{p['id']} {p['sembol']}",
        )
        done += 1
        print(f"[ogren] tahmin #{p['id']} {p['sembol']}: {result['sonuc']}, yön doğru={result['yon_dogru']}")
    return done


def learn_from_signals(kb: KnowledgeBase) -> int:
    """Kapanan (girilmiş) sinyallerin her birinden ders çıkar."""
    rows = [dict(r) for r in kb.db.execute(
        "SELECT * FROM sinyaller WHERE durum='kapandi' AND ders_alindi=0 ORDER BY id")]
    for sig in rows:
        detail = {k: sig[k] for k in (
            "sembol", "yon", "kaldirac", "mod", "zaman_dilimi", "olusturma", "olusturma_fiyati", "giris_alt", "giris_ust", "stop",
            "hedef1", "hedef2", "guven", "gerekce", "giris_fiyati", "giris_zamani", "tp1_vuruldu",
            "cikis_fiyati", "cikis_zamani", "sonuc", "r_katsayi", "kullanici", "kullanici_giris", "kullanici_cikis")}
        try:  # stop sonrası fiyat ne yaptı? (stop çok mu dardı anlamak için)
            after = market_data.ohlcv(sig["sembol"], "1h", limit=48,
                                      since_ms=int(datetime.fromisoformat(sig["cikis_zamani"]).timestamp() * 1000))
            detail["cikis_sonrasi_48s"] = {"en_yuksek": float(after["high"].max()), "en_dusuk": float(after["low"].min())}
        except Exception:
            pass
        resp = llm.client().beta.messages.parse(
            max_tokens=4000,
            messages=[{"role": "user", "content": (
                "Verdiğin bir al-sat sinyali kapandı. Sonucu gerekçenle karşılaştır ve Türkçe ders çıkar. "
                "Stop çok mu dardı/genişti, giriş erken/geç miydi, hedef gerçekçi miydi, kârlıysa şans mıydı? "
                "yon=short ise düşüşten kazanılan açığa satış işlemidir. "
                "R katsayısı: +2R = riskin iki katı kâr, -1R = tam stop.\n\n"
                + json.dumps(detail, ensure_ascii=False)
            )}],
            output_format=HataDersi,
            **llm.common(effort="medium"),
        )
        llm.check(resp)
        h: HataDersi = resp.parsed_output
        kb.add_note(
            "hata_dersi",
            f"Sinyal sonucu ({(sig.get('yon') or 'long').upper()}): {sig['sonuc']} ({sig['r_katsayi']:+}R), mod {sig['mod']} {sig['zaman_dilimi']}\n"
            f"Ne oldu: {h.ne_oldu}\nNeden: {h.neden}\nDers: {h.ders}\nGüven ayarı: {h.guven_ayari}",
            baslik=h.ders[:120], kaynak=f"sinyal#{sig['id']} {sig['sembol']}",
        )
        kb.update_signal(sig["id"], ders_alindi=1)
        print(f"[ogren] sinyal #{sig['id']} {sig['sembol']}: {sig['sonuc']} {sig['r_katsayi']:+}R — ders çıkarıldı")
    return len(rows)


# Kısa vadeli, kaldıraçlı LONG/SHORT işlem için konu ağırlıkları
CATEGORY_WEIGHT = {"risk_yonetimi": 3.0, "teknik": 3.0, "psikoloji": 2.0, "makro": 1.0, "temel": 1.0,
                   "on_chain": 1.0, "diger": 0.5}
STOP = {"olarak", "daha", "veya", "ancak", "eğer", "zaman", "durumda", "için", "gibi", "kadar", "olan",
        "the", "and", "with", "when", "that", "this", "from", "into"}


def _stems(text: str) -> frozenset[str]:
    """Kaba Türkçe kök: kelimenin ilk 5 harfi (ekleri yok sayar)."""
    words = re.findall(r"[a-zçğıöşü0-9]{4,}", text.lower())
    return frozenset(w[:5] for w in words if w not in STOP)


def select_book_lessons(rows: list[dict], limit: int = 120) -> list[dict]:
    """Kitap derslerinden en değerlilerini seçer (ücretsiz, LLM yok).

    Puan = konu ağırlığı × (kaç farklı kitapta benzer ders geçiyor). Benzer dersler tek temsilciyle alınır.
    rows: {kaynak, baslik, icerik} ('icerik' "[kategori] kural\nGeçerli: ..." biçiminde).
    """
    items = []
    for r in rows:
        first = r["icerik"].split("\n", 1)[0]
        m = re.match(r"\[(\w+)\]\s*(.*)", first)
        kat, kural = (m.group(1), m.group(2)) if m else ("diger", first)
        items.append(r | {"kategori": kat, "kural": kural, "kok": _stems(kural)})
    # Ters dizin; çok yaygın kökler (derslerin %5'inden fazlası) benzerlik için bilgi taşımaz
    df = Counter(k for it in items for k in it["kok"])
    common = {k for k, c in df.items() if c > max(20, len(items) * 0.05)}
    index = defaultdict(list)
    for i, it in enumerate(items):
        it["kok"] = it["kok"] - common
        for k in it["kok"]:
            index[k].append(i)

    def similar(a, b) -> bool:
        if not a["kok"] or not b["kok"]:
            return False
        return len(a["kok"] & b["kok"]) / len(a["kok"] | b["kok"]) >= 0.4

    for i, it in enumerate(items):
        cands = {j for k in it["kok"] for j in index[k] if j != i}
        books = {items[j]["kaynak"] for j in cands if items[j]["kaynak"] != it["kaynak"] and similar(it, items[j])}
        it["destek"] = 1 + len(books)
        it["puan"] = CATEGORY_WEIGHT.get(it["kategori"], 0.5) * it["destek"]

    chosen: list[dict] = []
    for it in sorted(items, key=lambda x: -x["puan"]):
        if len(chosen) >= limit:
            break
        if any(similar(it, c) for c in chosen):
            continue  # aynı dersin başka kitaptaki kopyası zaten seçildi
        chosen.append(it)
    return chosen


def _lesson_line(r: dict) -> str:
    support = f", {r['destek']} kitapta" if r["destek"] > 1 else ""
    return f"- [{r['kategori']}{support}] ({r['kaynak']}) {r['icerik'][:300]}"


def update_playbook(kb: KnowledgeBase, from_books: bool = False) -> bool:
    """Hata dersleri + kitap dersleri + istatistiklerle playbook'u yeniden yaz.
    from_books=True: henüz kapanan işlem olmasa da yeni okunan kitaplara göre güncelle."""
    errors = kb.db.execute(
        "SELECT kaynak, icerik FROM notlar WHERE tur='hata_dersi' ORDER BY id DESC LIMIT 60"
    ).fetchall()
    if not errors and not from_books:
        print("[ogren] henüz değerlendirilmiş tahmin yok; playbook değişmedi")
        return False
    books = select_book_lessons([dict(r) for r in kb.db.execute(
        "SELECT kaynak, baslik, icerik FROM notlar WHERE tur='kitap_dersi'")])
    if not errors and not books:
        return False
    prompt = (
        "Sen bir kripto analistisin ve kendi çalışma kitabını (playbook) güncelliyorsun.\n"
        f"Bir kuralı 'kanıtlanmış' saymak için en az {config.MIN_EVIDENCE} tahminle desteklenmesi gerekir; "
        "daha azsa 'deneme' olarak işaretle. Çürütülen kuralları kaldır, çelişen kuralları birleştir. "
        "Kitaplardan gelen kuralları kendi sonuçlarınla henüz kanıtlanmadıkça '(kitap, deneme)' diye işaretle; "
        "yalnız kripto ve kısa/orta vadeli LONG/SHORT işlemlere uygulanabilir, ölçülebilir olanları al "
        "(giriş teyidi, stop yeri, pozisyon büyüklüğü, kaldıraç, psikoloji/disiplin). "
        "En fazla 25 madde, kısa ve uygulanabilir. Yalnızca yeni playbook'u Markdown olarak yaz.\n\n"
        f"## Mevcut playbook\n{kb.playbook()}\n\n"
        f"## Tahmin istatistikleri\n{json.dumps(kb.stats(), ensure_ascii=False)}\n\n"
        f"## Sinyal istatistikleri (R = risk birimi; ortalama_R > 0 ise kârlı)\n"
        f"{json.dumps(kb.signal_stats(), ensure_ascii=False)}\n"
        "Hangi mod/zaman diliminde zarar ediliyorsa o modda kuralları sıkılaştır (daha yüksek güven, "
        "daha güçlü teyit) veya o modda sinyal vermeyi bırak.\n\n"
        "## Tahmin ve sinyallerden çıkarılan dersler (yeniden eskiye)\n"
        + "\n---\n".join(f"{r['kaynak']}: {r['icerik']}" for r in errors)
        + "\n\n## Kitaplardan dersler (önem sırasına göre; 'N kitapta' = birden çok kitabın tekrarladığı, daha güvenilir)\n"
        + "\n".join(_lesson_line(r) for r in books)
    )
    resp = llm.client().beta.messages.create(
        max_tokens=8000, messages=[{"role": "user", "content": prompt}], **llm.common(effort="high")
    )
    llm.check(resp)
    surum = kb.save_playbook(llm.text_of(resp))
    print(f"[ogren] playbook sürüm {surum} kaydedildi")
    return True
