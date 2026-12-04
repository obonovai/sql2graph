"""Anthropic client tests: config validation, prompt-cache marking of the system
block, and system-handling when no system messages are present."""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from sql2graph import AnthropicConfig, LLMRefusalError, accepts_temperature


def test_anthropic_config_rejects_negative_max_retries() -> None:
    with pytest.raises(ValidationError):
        AnthropicConfig(max_retries=-1)


def test_anthropic_chat_marks_system_prompt_cacheable() -> None:
    """System block must carry cache_control=ephemeral so multi-iteration
    translations reuse the schema+rules prompt instead of re-sending it.
    """
    from sql2graph.llm.anthropic import AnthropicLLMClient

    with patch("sql2graph.llm.anthropic.Anthropic") as mock_anthropic:
        mock_response = MagicMock()
        mock_response.content = [MagicMock(type="text", text="ok")]
        mock_response.usage = None
        mock_anthropic.return_value.messages.create.return_value = mock_response

        client = AnthropicLLMClient(AnthropicConfig(api_key="sk-ant-test", model="claude-x"))
        client.chat(
            [
                {"role": "system", "content": "you are a translator"},
                {"role": "user", "content": "translate this"},
            ]
        )

        call_kwargs = mock_anthropic.return_value.messages.create.call_args.kwargs
        assert call_kwargs["system"] == [
            {
                "type": "text",
                "text": "you are a translator",
                "cache_control": {"type": "ephemeral"},
            }
        ]
        assert call_kwargs["messages"] == [{"role": "user", "content": "translate this"}]


def test_anthropic_chat_omits_system_when_no_system_messages() -> None:
    """When the flat message list has no system entries, the `system`
    kwarg is omitted entirely: adding an empty cacheable block would be
    both wasteful and (for an empty string) likely rejected by the API.
    """
    from sql2graph.llm.anthropic import AnthropicLLMClient

    with patch("sql2graph.llm.anthropic.Anthropic") as mock_anthropic:
        mock_response = MagicMock()
        mock_response.content = [MagicMock(type="text", text="ok")]
        mock_response.usage = None
        mock_anthropic.return_value.messages.create.return_value = mock_response

        client = AnthropicLLMClient(AnthropicConfig(api_key="sk-ant-test", model="claude-x"))
        client.chat([{"role": "user", "content": "hello"}])

        call_kwargs = mock_anthropic.return_value.messages.create.call_args.kwargs
        assert "system" not in call_kwargs


def _chat_kwargs(config: AnthropicConfig) -> dict[str, object]:
    """Run one chat call against a mocked SDK and return the request kwargs."""
    from sql2graph.llm.anthropic import AnthropicLLMClient

    with patch("sql2graph.llm.anthropic.Anthropic") as mock_anthropic:
        mock_response = MagicMock()
        mock_response.content = [MagicMock(type="text", text="ok")]
        mock_response.usage = None
        mock_anthropic.return_value.messages.create.return_value = mock_response

        AnthropicLLMClient(config).chat([{"role": "user", "content": "hello"}])
        kwargs: dict[str, object] = mock_anthropic.return_value.messages.create.call_args.kwargs
        return kwargs


@pytest.mark.parametrize(
    "model",
    ["claude-haiku-4-5", "claude-haiku-4-5-20251001", "claude-opus-4-6", "claude-sonnet-4-6", "claude-opus-4-5"],
)
def test_older_models_receive_temperature(model: str) -> None:
    assert accepts_temperature(model)
    kwargs = _chat_kwargs(AnthropicConfig(api_key="sk-ant-test", model=model, temperature=0.3))
    assert kwargs["temperature"] == 0.3


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-opus-5",
        "claude-opus-5-5",
        "claude-sonnet-5",
        "claude-sonnet-5-5",
        "claude-haiku-5-5",
        "claude-fable-5-2",
        "claude-some-future-model",
    ],
)
def test_newer_and_unknown_models_get_no_temperature(model: str) -> None:
    """Newer models 400 on `temperature`; an unknown id is treated the same way
    because leaving the parameter out is always valid."""
    assert not accepts_temperature(model)
    kwargs = _chat_kwargs(AnthropicConfig(api_key="sk-ant-test", model=model, temperature=0.3))
    assert "temperature" not in kwargs


def test_default_model_gets_no_temperature() -> None:
    assert not accepts_temperature(AnthropicConfig().model)


def test_effort_and_thinking_reach_the_request() -> None:
    kwargs = _chat_kwargs(AnthropicConfig(api_key="sk-ant-test", effort="low", thinking="adaptive"))
    assert kwargs["extra_body"] == {"output_config": {"effort": "low"}}
    assert kwargs["thinking"] == {"type": "adaptive"}


def test_effort_and_thinking_omitted_by_default() -> None:
    kwargs = _chat_kwargs(AnthropicConfig(api_key="sk-ant-test"))
    assert "extra_body" not in kwargs
    assert "thinking" not in kwargs


def test_refusal_raises_instead_of_returning_empty_text() -> None:
    from sql2graph.llm.anthropic import AnthropicLLMClient

    with patch("sql2graph.llm.anthropic.Anthropic") as mock_anthropic:
        mock_response = MagicMock()
        mock_response.content = []
        mock_response.usage = None
        mock_response.stop_reason = "refusal"
        mock_response.stop_details = MagicMock(category="cyber")
        mock_anthropic.return_value.messages.create.return_value = mock_response

        client = AnthropicLLMClient(AnthropicConfig(api_key="sk-ant-test"))
        with pytest.raises(LLMRefusalError, match="cyber"):
            client.chat([{"role": "user", "content": "hello"}])
