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


def update_playbook(kb: KnowledgeBase) -> bool:
    """Hata dersleri + kitap dersleri + istatistiklerle playbook'u yeniden yaz."""
    errors = kb.db.execute(
        "SELECT kaynak, icerik FROM notlar WHERE tur='hata_dersi' ORDER BY id DESC LIMIT 60"
    ).fetchall()
    if not errors:
        print("[ogren] henüz değerlendirilmiş tahmin yok; playbook değişmedi")
        return False
    books = kb.db.execute(
        "SELECT kaynak, baslik FROM notlar WHERE tur='kitap_dersi' ORDER BY id DESC LIMIT 80"
    ).fetchall()
    prompt = (
        "Sen bir kripto analistisin ve kendi çalışma kitabını (playbook) güncelliyorsun.\n"
        f"Bir kuralı 'kanıtlanmış' saymak için en az {config.MIN_EVIDENCE} tahminle desteklenmesi gerekir; "
        "daha azsa 'deneme' olarak işaretle. Çürütülen kuralları kaldır, çelişen kuralları birleştir. "
        "En fazla 25 madde, kısa ve uygulanabilir. Yalnızca yeni playbook'u Markdown olarak yaz.\n\n"
        f"## Mevcut playbook\n{kb.playbook()}\n\n"
        f"## Performans istatistikleri\n{json.dumps(kb.stats(), ensure_ascii=False)}\n\n"
        "## Tahminlerden çıkarılan dersler (yeniden eskiye)\n"
        + "\n---\n".join(f"{r['kaynak']}: {r['icerik']}" for r in errors)
        + "\n\n## Kitaplardan dersler (başlıklar)\n"
        + "\n".join(f"- ({r['kaynak']}) {r['baslik']}" for r in books)
    )
    resp = llm.client().beta.messages.create(
        max_tokens=8000, messages=[{"role": "user", "content": prompt}], **llm.common(effort="high")
    )
    llm.check(resp)
    surum = kb.save_playbook(llm.text_of(resp))
    print(f"[ogren] playbook sürüm {surum} kaydedildi")
    return True
