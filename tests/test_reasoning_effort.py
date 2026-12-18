"""`agent.reasoning_effort` reaches the chat-completions request.

OpenAI and Azure read `reasoning_effort` directly; vLLM hands it to the chat
template as the `reasoning_effort` variable (GLM-5.3-Flash: low/high, anything
else is max). Unset, the request must not carry it at all, so models that
reject the field keep working.
"""
from __future__ import annotations

from types import SimpleNamespace

import hydra
import pytest
from hydra import compose, initialize
from openai.resources.chat.completions import Completions


@pytest.fixture
def sent(monkeypatch):
    """Record the kwargs of the request the OpenAI client would send."""
    recorded = {}

    def fake_create(self, **kwargs):
        recorded.update(kwargs)
        msg = SimpleNamespace(content="ok", tool_calls=None, reasoning_content=None)
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    monkeypatch.setattr(Completions, "create", fake_create)
    # Nothing is sent, so no real key is needed -- and a real one in the
    # environment is never read: CI has none, and a test must not need one.
    monkeypatch.setenv("GPT55_API_KEY", "test-key-never-sent")
    return recorded


def request(agent: str, *overrides: str):
    """Build the agent's chat model and send one request through its client."""
    with initialize(version_base=None, config_path="../config/"):
        cfg = compose(
            config_name="config",
            overrides=[f"agent={agent}", "agent.hostname=node-001", *overrides],
        )
    model = hydra.utils.instantiate(cfg.agent).make_chat_model_flags().make_model()
    model.client.chat.completions.create(model="m", messages=[])
    return model


@pytest.mark.parametrize(
    "agent", ["DeepSeek-V4.1-Flash-computer-use", "Qwen3.8-27B-computer-use", "GPT-5.5-computer-use"]
)
def test_reasoning_effort_is_sent_when_set(agent, sent):
    request(agent, "+agent.reasoning_effort=high")
    assert sent["reasoning_effort"] == "high"


def test_native_tool_agents_send_tools_and_effort_together(sent):
    request("DeepSeek-V4.1-Flash-computer-use", "+agent.reasoning_effort=low")
    assert sent["reasoning_effort"] == "low"
    assert sent["tool_choice"] == "required" and sent["tools"]


@pytest.mark.parametrize("agent", ["DeepSeek-V4.1-Flash-computer-use", "Qwen3.8-27B-computer-use"])
def test_unset_reasoning_effort_is_not_sent(agent, sent):
    assert request(agent).reasoning_effort is None
    assert "reasoning_effort" not in sent
