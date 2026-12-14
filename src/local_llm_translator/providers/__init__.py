import httpx

from ..config import ProviderConfig
from .base import Provider
from .ollama import OllamaProvider
from .openai_compat import OpenAICompatibleProvider


def create_provider(config: ProviderConfig, client: httpx.AsyncClient) -> Provider:
    if config.kind == "ollama":
        return OllamaProvider(config, client)
    return OpenAICompatibleProvider(config, client)
