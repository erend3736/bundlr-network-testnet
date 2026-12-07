"""Kendini geliştirme döngüsü: tahminleri puanla, hatalardan ders çıkar, playbook'u güncelle."""
from __future__ import annotations

import json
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


def update_playbook(kb: KnowledgeBase, from_books: bool = False) -> bool:
    """Hata dersleri + kitap dersleri + istatistiklerle playbook'u yeniden yaz.
    from_books=True: henüz kapanan işlem olmasa da yeni okunan kitaplara göre güncelle."""
    errors = kb.db.execute(
        "SELECT kaynak, icerik FROM notlar WHERE tur='hata_dersi' ORDER BY id DESC LIMIT 60"
    ).fetchall()
    if not errors and not from_books:
        print("[ogren] henüz değerlendirilmiş tahmin yok; playbook değişmedi")
        return False
    # Her kitaptan eşit pay (yalnız son kitap baskın olmasın); toplam ~120 ders
    n_books = kb.db.execute("SELECT COUNT(DISTINCT kaynak) FROM notlar WHERE tur='kitap_dersi'").fetchone()[0] or 1
    per_book = max(10, 120 // n_books)
    books = kb.db.execute(
        "SELECT kaynak, baslik, icerik FROM (SELECT kaynak, baslik, icerik, "
        "ROW_NUMBER() OVER (PARTITION BY kaynak ORDER BY random()) rn FROM notlar WHERE tur='kitap_dersi') "
        "WHERE rn <= ?", (per_book,)
    ).fetchall()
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
        + "\n\n## Kitaplardan dersler (başlıklar)\n"
        + "\n".join(f"- ({r['kaynak']}) {r['baslik']}: {r['icerik'][:300]}" for r in books)
    )
    resp = llm.client().beta.messages.create(
        max_tokens=8000, messages=[{"role": "user", "content": prompt}], **llm.common(effort="high")
    )
    llm.check(resp)
    surum = kb.save_playbook(llm.text_of(resp))
    print(f"[ogren] playbook sürüm {surum} kaydedildi")
    return True
