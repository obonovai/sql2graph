"""Anthropic LLM backend (direct API).

Anthropic's Python SDK exposes Claude through several routing backends
(the direct API at ``api.anthropic.com``, AWS Bedrock, and Google Vertex AI)
all sharing the same ``Messages`` interface. This module wraps the
*direct* variant (``Anthropic``), which authenticates with an API key
issued from the Anthropic console.

Naming note: an earlier revision of this module used ``AnthropicVertex``
(``anthropic[vertex]`` extra) so that authentication went through Google
Application Default Credentials. The thesis project later migrated to a
purchased Anthropic license routed through the direct API; the class name
stayed ``AnthropicLLMClient`` because the LLM is what it always was; only
the routing changed.

The class implements the :class:`sql2graph.llm.LLMClient` Protocol.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any, Literal

from anthropic import Anthropic, AsyncAnthropic
from pydantic import BaseModel, ConfigDict, Field

from sql2graph.llm.usage import ChatReply, TokenUsage

logger = logging.getLogger(__name__)


class AnthropicConfig(BaseModel):
    """Configuration for Claude via the direct Anthropic API.

    ``api_key`` is optional in the YAML: when omitted (or set to ``None``)
    the upstream SDK falls back to the ``ANTHROPIC_API_KEY`` environment
    variable. Keeping the key in the shell environment rather than in the
    YAML is the recommended posture: the YAML file can then be committed
    to version control without leaking secrets.

    The discriminator field ``provider="anthropic"`` is what
    :data:`sql2graph.llm.ModelConfig` uses to dispatch
    :func:`sql2graph.llm.load_model_config` to this class when parsing a
    YAML model config.

    ``max_retries`` is forwarded to the upstream SDK's
    :class:`anthropic.Anthropic` constructor; the SDK does exponential
    backoff with jitter on 408/409/429/5xx and connection errors. The
    default of 3 is one above the SDK's own default of 2, a small
    deliberate bump because losing several iterations of a translation to
    a single transient blip is much more painful than retrying once more.
    """

    model_config = ConfigDict(extra="forbid")

    provider: Literal["anthropic"] = "anthropic"
    api_key: str | None = None
    model: str = "claude-opus-5-5"
    # Sent only to models that still accept it (see :func:`accepts_temperature`);
    # ignored for every newer model, where ``effort`` is the control instead.
    temperature: float = 0.1
    # Thinking tokens count against this cap, and Opus 5.5 / Fable always think,
    # so the default leaves room for reasoning plus the answer.
    max_output_tokens: int = 16000
    max_retries: int = Field(default=3, ge=0)

    # Reasoning controls. ``thinking="adaptive"`` sends ``{"type": "adaptive"}``.
    # ``"off"`` (the default) sends no ``thinking`` parameter at all, so the model's
    # own default applies: Opus 4.7/4.8 then run without thinking, while Opus 5,
    # Opus 5.5, Sonnet 5 / 5.5, Haiku 5.5 and Fable think adaptively (on Opus 5.5
    # and Fable thinking cannot be disabled). ``effort`` maps to the API's
    # ``output_config.effort`` (``low|medium|high|xhigh|max``); ``None`` sends
    # nothing, i.e. the model's default (``medium`` on Opus 5.5 and Haiku 5.5,
    # ``high`` elsewhere). The older ``budget_tokens`` form is rejected (HTTP 400)
    # by every model from Opus 4.7 on, so it is not wired up.
    thinking: Literal["off", "adaptive"] = "off"
    effort: Literal["low", "medium", "high", "xhigh", "max"] | None = None


class AnthropicLLMClient:
    """Synchronous chat client for the direct Anthropic API.

    Anthropic's Messages API distinguishes system turns from user/assistant
    turns by parameter, not by message role. :meth:`chat` therefore pulls
    every ``role == "system"`` message out of the framework's flat message
    list and concatenates them into the request's ``system`` parameter,
    leaving only user/assistant turns in ``messages``.

    The system block is marked ``cache_control: ephemeral`` so Anthropic's
    prompt cache reuses it across the generate-validate-fix iterations of a
    single translation (where the schema mapping + target rules + feature
    rules are byte-identical on every call). The cache silently no-ops below
    the per-model minimum (1024 tokens for most models, 2048 for Haiku) and
    has a 5-minute TTL; both are fine for our use case.

    Token usage from each response is logged at INFO level so verbose
    callers can surface per-call consumption, useful for tracking spend
    against a budget cap. Cache hit/creation counts are logged alongside.
    """

    def __init__(self, config: AnthropicConfig) -> None:
        # `api_key=None` triggers the SDK's ANTHROPIC_API_KEY fallback.
        self._client = Anthropic(api_key=config.api_key, max_retries=config.max_retries)
        self._model = config.model
        self._temperature = config.temperature
        self._max_tokens = config.max_output_tokens
        self._thinking = config.thinking
        self._effort = config.effort

    def chat(self, messages: list[dict[str, Any]], *, temperature: float | None = None) -> ChatReply:
        kwargs = _build_anthropic_kwargs(
            messages,
            model=self._model,
            max_tokens=self._max_tokens,
            temperature=self._temperature if temperature is None else temperature,
            thinking=self._thinking,
            effort=self._effort,
        )
        response = self._client.messages.create(**kwargs)
        usage = _anthropic_usage(response, self._model)
        return ChatReply(text=_extract_anthropic_text(response), usage=usage)

    def close(self) -> None:
        """No-op: ``Anthropic`` manages its own HTTP session lifecycle."""
        return None


# Every Claude model from Opus 4.7 on (Opus 4.7 / 4.8 / 5 / 5.5, Sonnet 5 / 5.5,
# Haiku 5.5, Fable, Mythos) rejects `temperature` with HTTP 400, so the rule is an
# allowlist: only these older models receive it. An unknown or future model id
# gets no `temperature`, which is always a valid request. Matched by prefix so
# dated snapshots (e.g. `claude-haiku-4-5-20251001`) are covered.
_SAMPLING_PREFIXES = (
    "claude-opus-4-5",
    "claude-opus-4-6",
    "claude-sonnet-4-6",
    "claude-haiku-4-5",
)


def accepts_temperature(model: str) -> bool:
    """True if this Claude model still accepts a ``temperature`` setting."""
    return any(model.startswith(prefix) for prefix in _SAMPLING_PREFIXES)


class LLMRefusalError(RuntimeError):
    """The model declined the request (``stop_reason == "refusal"``).

    Newer Claude models run safety classifiers that can end a response this way
    with HTTP 200 and little or no text. Raising keeps an empty reply from being
    treated as a (failed) translation.
    """


def _build_anthropic_kwargs(
    messages: list[dict[str, Any]],
    *,
    model: str,
    max_tokens: int,
    temperature: float,
    thinking: str = "off",
    effort: str | None = None,
) -> dict[str, Any]:
    """Shared kwargs builder for the sync and async Anthropic clients.

    Separates system turns from user/assistant turns and marks the system
    block ``cache_control: ephemeral`` so the prompt cache is shared across
    the generate-validate-fix iterations of a single translation.
    """
    system_parts: list[str] = []
    chat_messages: list[dict[str, Any]] = []
    for message in messages:
        if message["role"] == "system":
            system_parts.append(message["content"])
        else:
            chat_messages.append({"role": message["role"], "content": message["content"]})

    system_text = "\n\n".join(system_parts) if system_parts else None

    kwargs: dict[str, Any] = {
        "model": model,
        "max_tokens": max_tokens,
        "messages": chat_messages,
    }
    # Only send `temperature` to models that still accept it; newer models 400 on
    # it (the escalation path also routes a higher temperature through here, so
    # this guard covers both call sites).
    if accepts_temperature(model):
        kwargs["temperature"] = temperature
    if system_text is not None:
        kwargs["system"] = [
            {
                "type": "text",
                "text": system_text,
                "cache_control": {"type": "ephemeral"},
            }
        ]
    # Only adaptive thinking is wired up (the `budget_tokens` form 400s on every
    # model from Opus 4.7 on). `effort` rides in `extra_body`
    # so it reaches the request body regardless of whether the installed SDK types
    # `output_config` yet; the API reads it identically either way.
    if thinking == "adaptive":
        kwargs["thinking"] = {"type": "adaptive"}
    if effort is not None:
        kwargs["extra_body"] = {"output_config": {"effort": effort}}
    return kwargs


def _anthropic_usage(response: Any, model: str) -> TokenUsage:
    """Extract token usage from an Anthropic response, logging it in passing.

    Shared by the sync and async clients. Returns a zeroed :class:`TokenUsage`
    when the response carries no usage block. ``input_tokens`` is the *uncached*
    prompt portion; the API reports cache reads/writes separately, which map
    onto the ``cache_read_tokens`` / ``cache_creation_tokens`` fields.
    """
    # A ``thinking`` (or ``redacted_thinking``) content block is present only when the
    # model actually engaged extended thinking -- adaptive thinking omits the block
    # entirely when it decides not to think -- so its presence is the exact "thinking
    # used" signal (independent of ``display``, which only controls the block's text).
    thinking_used = any(
        getattr(block, "type", None) in ("thinking", "redacted_thinking")
        for block in (getattr(response, "content", None) or [])
    )
    if response.usage is None:
        return TokenUsage(thinking_used=thinking_used)
    usage = TokenUsage(
        input_tokens=response.usage.input_tokens,
        output_tokens=response.usage.output_tokens,
        cache_read_tokens=getattr(response.usage, "cache_read_input_tokens", 0) or 0,
        cache_creation_tokens=getattr(response.usage, "cache_creation_input_tokens", 0) or 0,
        thinking_used=thinking_used,
    )
    logger.info(
        "Anthropic call: input=%d output=%d cache_read=%d cache_write=%d thinking=%s tokens (model=%s)",
        usage.input_tokens,
        usage.output_tokens,
        usage.cache_read_tokens,
        usage.cache_creation_tokens,
        thinking_used,
        model,
    )
    return usage


def _raise_if_refused(response: Any) -> None:
    """Raise :class:`LLMRefusalError` when the response ended in a refusal."""
    if getattr(response, "stop_reason", None) != "refusal":
        return
    details = getattr(response, "stop_details", None)
    category = getattr(details, "category", None)
    suffix = f" (category: {category})" if isinstance(category, str) else ""
    raise LLMRefusalError(f"The model declined this request{suffix}.")


def _extract_anthropic_text(response: Any) -> str:
    """Shared response-extraction helper for sync and async clients."""
    _raise_if_refused(response)
    for block in response.content:
        if getattr(block, "type", None) == "text":
            return block.text or ""
    return ""


class AsyncAnthropicLLMClient:
    """Asynchronous chat client for the direct Anthropic API.

    Mirrors :class:`AnthropicLLMClient` shape for shape; the only
    differences are :meth:`chat` is ``async def`` and uses
    :class:`anthropic.AsyncAnthropic`, and :meth:`close` actually does work
    (the async SDK exposes ``aclose()`` on its underlying httpx client).

    Behavior (prompt caching, retry/backoff via the SDK, usage logging)
    is identical to the sync client. Same :class:`AnthropicConfig`; both
    clients can be constructed from the same loaded config.
    """

    def __init__(self, config: AnthropicConfig) -> None:
        self._client = AsyncAnthropic(api_key=config.api_key, max_retries=config.max_retries)
        self._model = config.model
        self._temperature = config.temperature
        self._max_tokens = config.max_output_tokens
        self._thinking = config.thinking
        self._effort = config.effort

    async def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        stream_to: Callable[[str], None] | None = None,
        temperature: float | None = None,
    ) -> ChatReply:
        kwargs = _build_anthropic_kwargs(
            messages,
            model=self._model,
            max_tokens=self._max_tokens,
            temperature=self._temperature if temperature is None else temperature,
            thinking=self._thinking,
            effort=self._effort,
        )

        if stream_to is None:
            response = await self._client.messages.create(**kwargs)
            usage = _anthropic_usage(response, self._model)
            return ChatReply(text=_extract_anthropic_text(response), usage=usage)

        # Streaming path: yields text deltas via ``stream_to`` while still
        # assembling the full text for the return value. ``get_final_message``
        # is what exposes the usage stats once the stream completes.
        text_buf: list[str] = []
        async with self._client.messages.stream(**kwargs) as stream:
            async for delta in stream.text_stream:
                text_buf.append(delta)
                stream_to(delta)
            final = await stream.get_final_message()
        _raise_if_refused(final)
        usage = _anthropic_usage(final, self._model)
        return ChatReply(text="".join(text_buf), usage=usage)

    async def close(self) -> None:
        """Release the underlying httpx connection pool."""
        await self._client.close()
