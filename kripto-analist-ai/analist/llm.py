"""Claude istemcisi ve ortak istek ayarları."""
from __future__ import annotations

from functools import lru_cache

import anthropic

from . import config


@lru_cache(maxsize=1)
def client() -> anthropic.Anthropic:
    # Kimlik bilgisi ortamdan: `ant auth login` profili veya ANTHROPIC_API_KEY
    return anthropic.Anthropic()


def common(effort: str = "high", model: str | None = None) -> dict:
    """Her isteğe eklenen ayarlar.

    - Uyarlanabilir düşünme Opus 5.5'te varsayılan olarak açıktır; derinliği `effort` belirler.
    - Güvenlik sınıflandırıcısı reddederse sunucu, varsayılan yedek modelle aynı isteği yeniden çalıştırır.
    """
    model = model or config.MODEL
    opts = {"model": model, "output_config": {"effort": effort}}
    if "haiku" not in model:  # Haiku'da sunucu tarafı yedek model yok
        opts |= {"betas": [config.FALLBACK_BETA], "fallbacks": "default"}
    return opts


def check(response) -> None:
    if response.stop_reason == "refusal":
        detail = getattr(response, "stop_details", None)
        raise RuntimeError(f"Model isteği reddetti: {getattr(detail, 'category', None)} {getattr(detail, 'explanation', '')}")
    if response.stop_reason == "max_tokens":
        raise RuntimeError("Yanıt max_tokens sınırında kesildi")


def text_of(response) -> str:
    return "\n".join(b.text for b in response.content if b.type == "text").strip()
