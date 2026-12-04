"""Model discovery: which models a provider currently offers.

:func:`list_models` asks the provider itself (Anthropic's Models API, or the
Ollama server's local model list), so callers such as a UI can offer a choice
instead of asking the user to type a model id. Each entry also says which
generation controls apply to that model, so the caller can show only the
settings that have an effect.
"""

from __future__ import annotations

from typing import Any

from anthropic import Anthropic
from ollama import Client
from pydantic import BaseModel

from sql2graph.llm.anthropic import accepts_temperature
from sql2graph.llm.ollama import OllamaConfig, _client_kwargs

# Order in which effort levels are reported (lowest to highest).
_EFFORT_ORDER: tuple[str, ...] = ("low", "medium", "high", "xhigh", "max")


class ModelInfo(BaseModel):
    """One model a provider offers, with the controls that apply to it."""

    id: str
    display_name: str
    # Whether a ``temperature`` setting reaches the model. False for newer Claude
    # models, where the client leaves it out of the request.
    accepts_temperature: bool
    # Supported values for ``AnthropicConfig.effort``; empty when the model has no
    # effort control (Ollama models, older Claude models).
    effort_levels: list[str] = []


def _anthropic_effort_levels(model: Any) -> list[str]:
    """Effort levels the Models API reports as supported for ``model``."""
    capabilities = getattr(model, "capabilities", None)
    if capabilities is None:
        return []
    tree: Any = capabilities.model_dump() if hasattr(capabilities, "model_dump") else capabilities
    effort = tree.get("effort") if isinstance(tree, dict) else None
    if not isinstance(effort, dict) or not effort.get("supported"):
        return []
    return [level for level in _EFFORT_ORDER if isinstance(effort.get(level), dict) and effort[level].get("supported")]


def _list_anthropic_models(api_key: str | None) -> list[ModelInfo]:
    # `api_key=None` triggers the SDK's ANTHROPIC_API_KEY fallback.
    client = Anthropic(api_key=api_key)
    try:
        # Iterating the page object follows pagination automatically.
        return [
            ModelInfo(
                id=model.id,
                display_name=getattr(model, "display_name", None) or model.id,
                accepts_temperature=accepts_temperature(model.id),
                effort_levels=_anthropic_effort_levels(model),
            )
            for model in client.models.list()
        ]
    finally:
        client.close()


def _list_ollama_models(host: str | None, api_key: str | None) -> list[ModelInfo]:
    # Same host / Bearer-header handling as the chat clients.
    client = Client(**_client_kwargs(OllamaConfig(host=host, api_key=api_key)))
    names = sorted({m.model for m in client.list().models if m.model})
    return [ModelInfo(id=name, display_name=name, accepts_temperature=True) for name in names]


def list_models(provider: str, *, host: str | None = None, api_key: str | None = None) -> list[ModelInfo]:
    """List the models ``provider`` currently offers.

    ``provider`` is one of :data:`sql2graph.llm.VALID_PROVIDERS`. ``api_key`` and
    (for Ollama) ``host`` follow the same rules as the config classes: when left
    as ``None`` the SDKs fall back to ``ANTHROPIC_API_KEY``, ``OLLAMA_API_KEY``
    and ``OLLAMA_HOST``. Anthropic results come back newest first; Ollama results
    are sorted by name.

    This makes a network call and lets the SDK's errors propagate (missing key,
    unreachable host), so callers can report why no list is available.
    """
    if provider == "anthropic":
        return _list_anthropic_models(api_key)
    if provider == "ollama":
        return _list_ollama_models(host, api_key)
    raise ValueError(f"Unknown provider: {provider!r}")
