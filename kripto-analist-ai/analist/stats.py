"""Olasılıkla düşünme: bir örüntüye ancak yeterli ve tutarlı kanıt varsa güven.

Botun "1-2 kere oldu, demek ki hep böyle" hatasına düşmemesi için bütün öğrenme kararları buradan geçer:
- Az örnekte (n < en_az) karar yok: "henüz bilmiyorum".
- Ortalama R'nin güven aralığı hesaplanır (tek taraflı ~%90). Aralığın TAMAMI sıfırın altındaysa
  "kötü", tamamı üstündeyse "iyi" denir; arada kalırsa "belirsiz" — şans eseri olabilir, davranış değişmez.
- Küçük örneklerde ortalama sıfıra doğru çekilir (temkinli tahmin): 3 kazanç tek başına "harika" demek değildir.
"""
from __future__ import annotations

import math

Z = 1.28          # tek taraflı ~%90 güven
PRIOR_N = 5       # küçük örneklerde ortalamayı 0R'ye doğru çeken "hayali" örnek sayısı
MIN_STD = 0.8     # R dağılımı için alt sınır (az örnekte std'yi olduğundan küçük görmemek için)


def summarize(rs: list[float]) -> dict:
    """R listesi -> n, ortalama, temkinli ortalama, kazanma oranı, güven aralığı."""
    n = len(rs)
    if not n:
        return {"n": 0, "ort": 0.0, "temkinli": 0.0, "kazanma": 0.0, "alt": None, "ust": None}
    mean = sum(rs) / n
    var = sum((r - mean) ** 2 for r in rs) / (n - 1) if n > 1 else 0.0
    sd = max(math.sqrt(var), MIN_STD)
    se = sd / math.sqrt(n)
    return {
        "n": n, "ort": round(mean, 3), "temkinli": round(sum(rs) / (n + PRIOR_N), 3),
        "kazanma": round(sum(r > 0 for r in rs) / n, 3),
        "alt": round(mean - Z * se, 3), "ust": round(mean + Z * se, 3),
    }


def verdict(rs: list[float], min_n: int = 10) -> tuple[str, dict]:
    """'kotu' | 'iyi' | 'belirsiz' | 'az_veri' ve özet."""
    s = summarize(rs)
    if s["n"] < min_n:
        return "az_veri", s
    if s["ust"] < 0:
        return "kotu", s
    if s["alt"] > 0:
        return "iyi", s
    return "belirsiz", s


def worse_than(group: list[float], rest: list[float], min_n: int = 15) -> bool:
    """Bir grup (ör. belli saatler) geri kalanından ANLAMLI biçimde kötü mü? (iki örnek farkı testi)"""
    a, b = summarize(group), summarize(rest)
    if a["n"] < min_n or b["n"] < min_n:
        return False
    sa = max(math.sqrt(sum((r - a["ort"]) ** 2 for r in group) / (a["n"] - 1)), MIN_STD)
    sb = max(math.sqrt(sum((r - b["ort"]) ** 2 for r in rest) / (b["n"] - 1)), MIN_STD)
    se = math.sqrt(sa ** 2 / a["n"] + sb ** 2 / b["n"])
    return (b["ort"] - a["ort"]) > 1.64 * se and a["ust"] < 0  # ~%95 eminim ve o grup gerçekten zarar ediyor


def better_than(new: list[float], old: list[float], min_n: int = 30) -> bool:
    """Yeni ayar eskisinden ANLAMLI biçimde iyi mi?"""
    a, b = summarize(new), summarize(old)
    if a["n"] < min_n or b["n"] < min_n:
        return False
    sa = max(math.sqrt(sum((r - a["ort"]) ** 2 for r in new) / (a["n"] - 1)), MIN_STD)
    sb = max(math.sqrt(sum((r - b["ort"]) ** 2 for r in old) / (b["n"] - 1)), MIN_STD)
    se = math.sqrt(sa ** 2 / a["n"] + sb ** 2 / b["n"])
    return (a["ort"] - b["ort"]) > Z * se


def describe(s: dict) -> str:
    if not s["n"]:
        return "veri yok"
    rng = f", büyük ihtimalle {s['alt']:+.2f}R ile {s['ust']:+.2f}R arası" if s["alt"] is not None else ""
    return f"{s['n']} işlem, %{s['kazanma'] * 100:.0f} kazanç, ortalama {s['ort']:+.2f}R{rng}"
