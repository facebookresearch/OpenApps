"""Tests for native tool calling in `VLLMChatModel`.

With `tools` set, the request carries the computer_use schema as `tools=` and
the server's --tool-call-parser returns `message.tool_calls`. The reply is
flattened back into <think>/<tool_call> text so the qwen3vl action_parser --
and the action history built from it -- work exactly as for the prompt-schema
Qwen agents. A dropped call or a mangled payload would score the episode 0
without any error, so the round trip is what is checked here.
"""
from __future__ import annotations

import json
from types import SimpleNamespace

import hydra
import pytest
from hydra import compose, initialize

from open_apps.agent.action_parsers.qwen3vl import Qwen3VLActionParser
from open_apps.agent.vLLM_agent import render_tool_call_message, with_native_tools

NATIVE_AGENTS = {
    "DeepSeek-V4.1-Flash-computer-use": "required",
    "Muse-Glimmer-1.5-30B-computer-use": "auto",
}


def tool_call(name: str, arguments: dict | str):
    if not isinstance(arguments, str):
        arguments = json.dumps(arguments)
    return SimpleNamespace(function=SimpleNamespace(name=name, arguments=arguments))


def message(content=None, tool_calls=None, reasoning_content=None):
    return SimpleNamespace(
        content=content, tool_calls=tool_calls, reasoning_content=reasoning_content
    )


def chat_model(agent: str):
    with initialize(version_base=None, config_path="../config/"):
        cfg = compose(config_name="config", overrides=[f"agent={agent}", "agent.hostname=node-001"])
    return hydra.utils.instantiate(cfg.agent).make_chat_model_flags().make_model()


def test_tool_call_round_trips_through_qwen3vl_parser():
    text = render_tool_call_message(
        message(
            content="Click the Send button.",
            tool_calls=[tool_call("computer_use", {"action": "mouse_click", "coordinate": [500, 250]})],
            reasoning_content="The send button is centered near the top.",
        )
    )
    parsed = Qwen3VLActionParser().parse(text, viewport=(1280, 800))
    assert parsed["action"] == "mouse_click(x=640, y=200)"
    assert parsed["think"] == "The send button is centered near the top."


def test_type_action_keeps_the_submit_newline():
    text = render_tool_call_message(
        message(tool_calls=[tool_call("computer_use", {"action": "type", "content": "hi\n"})])
    )
    assert "keyboard_type" in Qwen3VLActionParser().parse(text, viewport=(1280, 800))["action"]
    assert json.loads(text.split("<tool_call>\n")[1].split("\n</tool_call>")[0])["arguments"][
        "content"
    ] == "hi\n"


def test_reply_without_a_tool_call_has_no_tool_call_block():
    """The parser must see a missing call as a ParseError (retry), not an action."""
    assert "<tool_call>" not in render_tool_call_message(message(content="I think I'm done."))


@pytest.mark.parametrize(("agent", "tool_choice"), NATIVE_AGENTS.items())
def test_native_configs_send_a_json_serializable_schema(agent, tool_choice):
    model = chat_model(agent)
    assert model.tool_choice == tool_choice
    assert [t["function"]["name"] for t in model.tools] == ["computer_use"]
    json.dumps(model.tools)  # the OpenAI client serializes this verbatim


@pytest.mark.parametrize("agent", NATIVE_AGENTS)
def test_native_configs_are_screenshot_only(agent):
    with initialize(version_base=None, config_path="../config/"):
        cfg = compose(config_name="config", overrides=[f"agent={agent}"])
    assert cfg.agent.use_screenshot and not cfg.agent.use_axtree and not cfg.agent.get("use_html", False)
    assert "<tools>" not in cfg.agent.prompt_txt.system_prompt, "schema goes via tools=, not the prompt"


def test_request_carries_tools_and_reply_is_flattened():
    sent = {}

    def fake_create(**kwargs):
        sent.update(kwargs)
        msg = message(tool_calls=[tool_call("computer_use", {"action": "wait"})])
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])

    tools = chat_model("DeepSeek-V4.1-Flash-computer-use").tools
    completion = with_native_tools(fake_create, tools, "required")(
        model="m", messages=[], logprobs=False
    )
    assert sent["tools"] == tools and sent["tool_choice"] == "required"
    assert "logprobs" not in sent, "vLLM rejects logprobs alongside tool_choice=required"
    function = sent["tools"][0]["function"]
    assert function["strict"] is True
    properties = function["parameters"]["properties"]
    for field in ("coordinate", "delta"):
        schema = properties[field]
        assert schema["type"] == "array"
        assert schema["items"] == {"type": "integer"}
        assert schema["minItems"] == schema["maxItems"] == 2
    assert '"action": "wait"' in completion.choices[0].message.content


def test_configs_without_tools_leave_the_client_untouched():
    model = chat_model("Qwen3.8-27B-computer-use")
    assert model.tools is None
    assert model.client.chat.completions.create.__name__ != "create_with_tools"
