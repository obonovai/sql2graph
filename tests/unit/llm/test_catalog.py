"""Model catalog tests: ``list_models`` maps each provider's listing onto
``ModelInfo`` (SDK clients are mocked; no network)."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sql2graph import ModelInfo, list_models


def _effort(**levels: bool) -> dict[str, object]:
    tree: dict[str, object] = {"supported": any(levels.values())}
    tree.update({name: {"supported": supported} for name, supported in levels.items()})
    return tree


def test_anthropic_models_carry_per_model_controls() -> None:
    listing = [
        SimpleNamespace(
            id="claude-opus-5-5",
            display_name="Claude Opus 5.5",
            capabilities={"effort": _effort(low=True, medium=True, high=True, xhigh=True, max=True)},
        ),
        SimpleNamespace(
            id="claude-haiku-4-5-20251001",
            display_name="Claude Haiku 4.5",
            capabilities={"effort": _effort(low=False, medium=False, high=False, max=False)},
        ),
        # No capability data at all: still listed, with no effort control.
        SimpleNamespace(id="claude-future", display_name=None, capabilities=None),
    ]
    with patch("sql2graph.llm.catalog.Anthropic") as mock_anthropic:
        mock_anthropic.return_value.models.list.return_value = listing
        models = list_models("anthropic", api_key="sk-ant-test")

    mock_anthropic.assert_called_once_with(api_key="sk-ant-test")
    assert models == [
        ModelInfo(
            id="claude-opus-5-5",
            display_name="Claude Opus 5.5",
            accepts_temperature=False,
            effort_levels=["low", "medium", "high", "xhigh", "max"],
        ),
        ModelInfo(
            id="claude-haiku-4-5-20251001",
            display_name="Claude Haiku 4.5",
            accepts_temperature=True,
            effort_levels=[],
        ),
        ModelInfo(id="claude-future", display_name="claude-future", accepts_temperature=False, effort_levels=[]),
    ]


def test_ollama_models_are_sorted_and_accept_temperature() -> None:
    listing = SimpleNamespace(models=[SimpleNamespace(model="qwen3-coder:30b"), SimpleNamespace(model="gemma4:26b")])
    with patch("sql2graph.llm.catalog.Client") as mock_client:
        mock_client.return_value.list.return_value = listing
        models = list_models("ollama", host="http://x:1")

    mock_client.assert_called_once_with(host="http://x:1")
    assert [m.id for m in models] == ["gemma4:26b", "qwen3-coder:30b"]
    assert all(m.accepts_temperature and m.effort_levels == [] for m in models)


def test_ollama_api_key_is_sent_as_bearer_header() -> None:
    with patch("sql2graph.llm.catalog.Client") as mock_client:
        mock_client.return_value.list.return_value = SimpleNamespace(models=[])
        assert list_models("ollama", api_key="secret") == []

    mock_client.assert_called_once_with(host=None, headers={"Authorization": "Bearer secret"})


def test_unknown_provider_is_rejected() -> None:
    with pytest.raises(ValueError, match="Unknown provider"):
        list_models("openai")
