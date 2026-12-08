"""Piyasanın genel durumu: Korku/Açgözlülük endeksi, toplam piyasa değeri, BTC hakimiyeti,
trend coinler ve vadeli işlem fonlama oranları. Hepsi ücretsiz, anahtarsız kaynaklar."""
from __future__ import annotations

import json
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (compatible; KriptoAnalistAI/1.0)"}


def _get(url: str, timeout: int = 15):
    with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r:
        return json.loads(r.read().decode())


def fear_greed() -> dict:
    d = _get("https://api.alternative.me/fng/?limit=8")["data"]
    return {"bugun": f"{d[0]['value']} ({d[0]['value_classification']})",
            "dun": d[1]["value"], "gecen_hafta": d[7]["value"]}


def global_market() -> dict:
    d = _get("https://api.coingecko.com/api/v3/global")["data"]
    return {
        "toplam_piyasa_degeri_usd": round(d["total_market_cap"]["usd"]),
        "24s_degisim_%": round(d["market_cap_change_percentage_24h_usd"], 2),
        "btc_hakimiyeti_%": round(d["market_cap_percentage"]["btc"], 2),
        "eth_hakimiyeti_%": round(d["market_cap_percentage"]["eth"], 2),
    }


def trending() -> list[str]:
    d = _get("https://api.coingecko.com/api/v3/search/trending")
    return [c["item"]["symbol"] for c in d.get("coins", [])][:10]


def funding(symbols=("BTC/USDT:USDT", "ETH/USDT:USDT", "SOL/USDT:USDT")) -> dict:
    import ccxt

    ex = ccxt.binanceusdm({"enableRateLimit": True})
    out = {}
    for s in symbols:
        r = ex.fetch_funding_rate(s)
        out[s.split("/")[0]] = f"%{r['fundingRate'] * 100:.4f} (8 saatlik)"
    return out


def overview() -> dict:
    """Her parça bağımsız; biri hata verirse diğerleri yine döner."""
    out = {}
    for key, fn in (("korku_acgozluluk", fear_greed), ("genel_piyasa", global_market),
                    ("trend_coinler", trending), ("fonlama_oranlari", funding)):
        try:
            out[key] = fn()
        except Exception as exc:
            out[key] = f"alınamadı: {str(exc)[:80]}"
    return out
