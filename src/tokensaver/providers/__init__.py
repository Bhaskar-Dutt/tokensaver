"""LLM providers behind one interface. Select one with `build_provider(settings)`."""

import httpx2

from tokensaver.providers.base import (
    ChatCompletionRequest,
    ChatMessage,
    ModelLoading,
    PaidProviderDisabled,
    Provider,
    ProviderBadRequest,
    ProviderError,
    ProviderTimeout,
    ProviderUpstreamError,
    estimate_tokens,
)
from tokensaver.providers.claude import ClaudeProvider
from tokensaver.providers.guard import ensure_spend_allowed
from tokensaver.providers.ollama import OllamaProvider
from tokensaver.settings import Settings

__all__ = [
    "ChatCompletionRequest",
    "ChatMessage",
    "ClaudeProvider",
    "ModelLoading",
    "OllamaProvider",
    "PaidProviderDisabled",
    "Provider",
    "ProviderBadRequest",
    "ProviderError",
    "ProviderTimeout",
    "ProviderUpstreamError",
    "build_provider",
    "ensure_spend_allowed",
    "estimate_tokens",
]


def build_provider(
    settings: Settings, http_client: httpx2.AsyncClient | None = None
) -> Provider:
    """Create the adapter named by the PROVIDER setting."""
    if settings.provider == "claude":
        return ClaudeProvider(settings)
    return OllamaProvider(
        settings.ollama_base_url,
        settings.request_timeout_s,
        http_client=http_client,
        keep_alive=settings.ollama_keep_alive,
    )
