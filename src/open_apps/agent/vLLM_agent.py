# --- Standard Library Imports ---
import dataclasses
from dataclasses import asdict
import functools
import json
import logging
from pathlib import Path
from typing import Any

# --- Project Imports ---
from browsergym.experiments.agent import Agent, AgentInfo
from agentlab.agents.agent_args import AgentArgs as AgentLabAgentArgs
from agentlab.llm.chat_api import BaseModelArgs, ChatModel, AnthropicChatModel
from agentlab.llm.base_api import AbstractChatModel
import agentlab.agents.dynamic_prompting as dp
from agentlab.llm import tracking
from agentlab.llm.llm_utils import (
    Discussion,
    ParseError,
    SystemMessage,
)
from .utils import CustomActionSetArgs, retry, save_som_coordinates
from .vLLM_prompt import VllmMainPrompt, PromptFlags
from .action_parsers import get_action_parser

from anthropic import AnthropicBedrock
from omegaconf import OmegaConf
from openai import AzureOpenAI, OpenAI

# --- Logging Setup ---
logger = logging.getLogger(__name__)


@dataclasses.dataclass
class ModelArgs(BaseModelArgs):
    model_name: str = "demo"
    model_pretty_name: str = "demo"
    port: str = "8000"
    api_key: str = "AMI_RULZ"
    api_version: str = None
    hostname: str = "0.0.0.0/v1"
    host_name_updated_on: str = "2025-01-01:00:00:00"
    temperature: float = 0.5
    vision_support: bool = True
    max_tokens: int = 100
    client_type: str = "vllm"
    aws_access_key: str = None
    aws_secret_key: str = None
    aws_session_token: str = None
    aws_region: str = "us-west-2"
    base_url: str = None
    tools: list = None
    tool_choice: str = "auto"
    reasoning_effort: str = None

    def make_model(self) -> AbstractChatModel:
        logger.info(f"Creating Model with model_name: {self.model_name}")

        if self.client_type == "vllm" or self.client_type == "gemini":
            # Every self-hosted agent yaml ships `hostname: null` -- the node
            # serving the model is only known at launch time. Interpolating a
            # None straight into the URL yields "http://None:8000/v1", whose
            # DNS failure surfaces three minutes later as a bare
            # `RetryError: Connection error` (n_retry_server=3 x
            # min_retry_wait_time=60), naming neither the host nor the reason.
            # Fail here instead, while there is still something useful to say.
            if not str(self.hostname or "").strip() or self.hostname == "None":
                raise ValueError(
                    f"No vLLM hostname for {self.model_name!r}: agent.hostname is "
                    f"{self.hostname!r}. Pass the node serving the model, e.g. "
                    f"`agent.hostname=<node>`, or submit through "
                    f"`scripts/conduct_slurm.sh`, which discovers it. Check what "
                    f"is running with `squeue --me` and "
                    f"`curl http://<node>:{self.port}/v1/models`."
                )
            suffix = "v1" if self.client_type == "vllm" else ""
            base_url = f"http://{self.hostname}:{self.port}/{suffix}"
            client_args = {"base_url": base_url}
            client_class = OpenAI
            return VLLMChatModel(
                model_name=self.model_name,
                hostname=self.hostname,
                port=self.port,
                api_key=self.api_key,
                api_version=self.api_version,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                host_name_updated_on=self.host_name_updated_on,
                n_retry_server=3,
                min_retry_wait_time=60,
                client_class=client_class,
                client_args=client_args,
                tools=self.tools,
                tool_choice=self.tool_choice,
                reasoning_effort=self.reasoning_effort,
            )

        elif self.client_type == "azure":
            client_args = {
                "azure_endpoint": f"https://{self.hostname}",
                "api_version": self.api_version,
            }
            client_class = AzureOpenAI
            return VLLMChatModel(
                model_name=self.model_name,
                hostname=self.hostname,
                port=self.port,
                api_key=self.api_key,
                api_version=self.api_version,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                host_name_updated_on=self.host_name_updated_on,
                n_retry_server=3,
                min_retry_wait_time=60,
                client_class=client_class,
                client_args=client_args,
                reasoning_effort=self.reasoning_effort,
            )
        elif self.client_type == "aws":
            return BedrockChatModel(
                model_name=self.api_version,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                max_retry=3,
                aws_access_key=self.aws_access_key,
                aws_secret_key=self.aws_secret_key,
                aws_session_token=self.aws_session_token,
                aws_region=self.aws_region,
            )
        elif self.client_type == "openai":
            url = self.base_url if self.base_url else "https://api.openai.com/v1"
            client_args = {"base_url": url}
            client_class = OpenAI
            return VLLMChatModel(
                model_name=self.model_name,
                hostname=self.hostname,
                port=self.port,
                api_key=self.api_key,
                api_version=self.api_version,
                temperature=self.temperature,
                max_tokens=self.max_tokens,
                host_name_updated_on=self.host_name_updated_on,
                n_retry_server=3,
                min_retry_wait_time=60,
                client_class=client_class,
                client_args=client_args,
                reasoning_effort=self.reasoning_effort,
            )
        else:

            raise ValueError(f"Unknown client_type: {self.client_type}.")


class VLLMChatModel(ChatModel):
    def __init__(
        self,
        model_name,
        hostname,
        port,
        api_key="AMI_RULZ",
        api_version=None,
        temperature=0.5,
        max_tokens=100,
        n_retry_server=4,
        min_retry_wait_time=60,
        host_name_updated_on="2025-01-01:00:00:00",
        client_class=None,
        client_args=None,
        tools=None,
        tool_choice="auto",
        reasoning_effort=None,
    ):
        super().__init__(
            model_name=model_name,
            api_key=api_key,
            temperature=temperature,
            max_tokens=max_tokens,
            max_retry=n_retry_server,
            min_retry_wait_time=min_retry_wait_time,
            client_class=client_class,
            client_args=client_args,
            pricing_func=None,
        )
        self.host_name_updated_on = host_name_updated_on
        # OpenAI-style tool schemas. When set, the request carries `tools=` and
        # the server's --tool-call-parser decodes the model's native call
        # format (e.g. DeepSeek); the reply is rendered back to the
        # <think>/<tool_call> text the qwen3vl action_parser reads, so history
        # and parsing stay shared with the prompt-schema agents.
        if tools is not None and not isinstance(tools, list):
            tools = OmegaConf.to_container(tools, resolve=True)  # from the yaml
        self.tools = (
            [OmegaConf.to_container(t, resolve=True) if OmegaConf.is_config(t) else t for t in tools]
            if tools
            else None
        )
        self.tool_choice = tool_choice
        if self.tools:
            self.client.chat.completions.create = with_native_tools(
                self.client.chat.completions.create, self.tools, self.tool_choice
            )
        # Sent as the request's `reasoning_effort`: OpenAI and Azure read it
        # directly, and vLLM passes it to the chat template as the
        # `reasoning_effort` variable (GLM-5.3: low/high, otherwise max).
        self.reasoning_effort = reasoning_effort
        if reasoning_effort:
            self.client.chat.completions.create = functools.partial(
                self.client.chat.completions.create, reasoning_effort=reasoning_effort
            )


def with_native_tools(create, tools: list, tool_choice: str):
    """Wrap ``chat.completions.create`` to send ``tools=`` and flatten each
    reply with render_tool_call_message."""

    def create_with_tools(**kwargs):
        kwargs.pop("logprobs", None)
        completion = create(**kwargs, tools=tools, tool_choice=tool_choice)
        for choice in completion.choices:
            choice.message.content = render_tool_call_message(choice.message)
        return completion

    return create_with_tools


def render_tool_call_message(message) -> str:
    """Flatten an OpenAI chat message with native tool_calls into
    ``<think>reasoning</think>content<tool_call>{json}</tool_call>`` text."""
    parts = []
    reasoning = getattr(message, "reasoning_content", None) or getattr(message, "reasoning", None)
    if reasoning:
        parts.append(f"<think>{reasoning.strip()}</think>")
    if message.content:
        parts.append(message.content.strip())
    for call in message.tool_calls or []:
        try:
            arguments = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError:
            arguments = call.function.arguments
        payload = json.dumps({"name": call.function.name, "arguments": arguments})
        parts.append(f"<tool_call>\n{payload}\n</tool_call>")
    return "\n".join(parts)


class BedrockChatModel(AnthropicChatModel):
    def __init__(
        self,
        model_name,
        temperature=0.5,
        max_tokens=100,
        max_retry=3,
        aws_access_key=None,
        aws_secret_key=None,
        aws_session_token=None,
        aws_region="us-west-2",
    ):
        self.model_name = model_name
        self.temperature = temperature
        self.max_tokens = max_tokens
        self.max_retry = max_retry

        self.client = AnthropicBedrock(
            aws_access_key=aws_access_key,
            aws_secret_key=aws_secret_key,
            aws_session_token=aws_session_token,
            aws_region=aws_region,
        )


@dataclasses.dataclass
class AgentArgs(AgentLabAgentArgs):
    """
    This class takes the yaml config and categorize the arguments into different subsets
    It also instantiate the agent.
    """

    model_name: str = "demo"
    model_pretty_name: str = "demo"
    custom_actions: list[str] = dataclasses.field(default_factory=list)
    use_html: bool = False
    use_axtree: bool = False
    use_screenshot: bool = False
    save_som: bool = False
    extract_visible_tag: bool = False
    extract_clickable_tag: bool = False
    extract_coords: bool = False
    filter_visible_elements_only: bool = False  # filter elements that are not visible
    use_focused_element: bool = False  # use focused element in the observation
    # --- Agent Flags ---
    use_memory: bool = False
    use_thinking: bool = False
    use_concrete_example: bool = False
    use_abstract_example: bool = False
    # --- ARGS for history ---
    use_history: bool = False  # enable history
    use_action_history: bool = False  # enable action history
    use_think_history: bool = False  # enable think history
    # --- Output Flags ---
    save_dir: str = None  # directory to save set_of_marks_coordinates.json; set by launcher
    # --- Prompt Flags ---
    prompt_txt: dict = dataclasses.field(
        default_factory=dict
    )  # prompt text for the agent
    # --- ChatModel Flags ---
    hostname: str = "0.0.0.0/v1"
    port: str = "8000"
    api_key: str = "AMI_RULZ"
    api_version: str = None
    host_name_updated_on: str = "2025-01-01:00:00:00"
    temperature: float = 0.5
    max_tokens: int = 100
    client_type: str = "vllm"
    # --- AWS Bedrock Flags ---
    aws_access_key: str = None
    aws_secret_key: str = None
    aws_session_token: str = None
    aws_region: str = "us-west-2"
    base_url: str = None
    # Per-model-family action_parser (parser + coordinate space). See
    # open_apps.agent.action_parsers. Default preserves the flexible_parser path.
    action_parser: str = "uitars"
    # Coordinate space the model predicts in: None = raw viewport pixels,
    # N = normalized [0, N) grid (Qwen-VL/GLM-VL use 1000). None keeps the
    # action_parser's own default. See action_parsers.coords.rescale_xy.
    coord_scale: int = None
    # User-message sections to render; None = legacy default. See
    # VllmMainPrompt._SECTION_RENDERERS.
    prompt_sections: list[str] = None
    # Native tool calling: OpenAI-style tool schemas sent as `tools=` (see
    # VLLMChatModel). None keeps the schema in the system prompt.
    tools: list = None
    tool_choice: str = "auto"
    # Request reasoning_effort (none/minimal/low/medium/high/xhigh/max); None
    # leaves the model's default. See VLLMChatModel.
    reasoning_effort: str = None

    def make_flags(self) -> PromptFlags:
        return PromptFlags(
            # figure out what to include in generic prompt flags
            obs=dp.ObsFlags(
                use_html=self.use_html,
                use_ax_tree=self.use_axtree,
                use_focused_element=self.use_focused_element,
                # --- ARGS for screenshot ---
                use_screenshot=self.use_screenshot,
                use_som=self.save_som,
                extract_visible_tag=self.extract_visible_tag,
                extract_clickable_tag=self.extract_clickable_tag,
                extract_coords=self.extract_coords,
                filter_visible_elements_only=self.filter_visible_elements_only,
                # --- ARGS for history tory---
                use_history=self.use_history,
                use_action_history=self.use_action_history,
                use_think_history=self.use_think_history,
            ),
            action=dp.ActionFlags(
                action_set=CustomActionSetArgs(
                    subsets=["custom"],  # define a subset of the action space
                    custom_actions=self.custom_actions,  # list of custom actions
                    strict=False,  # less strict on the parsing of the actions
                    multiaction=False,  # does not enable the agent to take multiple actions at once
                ),
                multi_actions=False,
            ),
            # --- ARGS for agent ---
            use_thinking=self.use_thinking,  # enable thoughts
            use_concrete_example=self.use_concrete_example,  # keep
            use_abstract_example=self.use_abstract_example,  # keep
        )

    def make_chat_model_flags(self) -> ModelArgs:

        return ModelArgs(
            model_name=self.model_name,
            model_pretty_name=self.model_pretty_name,
            port=self.port,
            api_key=self.api_key,
            api_version=self.api_version,
            hostname=self.hostname,
            host_name_updated_on=self.host_name_updated_on,
            temperature=self.temperature,
            max_tokens=self.max_tokens,
            client_type=self.client_type,
            aws_access_key=self.aws_access_key,
            aws_secret_key=self.aws_secret_key,
            aws_session_token=self.aws_session_token,
            aws_region=self.aws_region,
            base_url=self.base_url,
            tools=self.tools,
            tool_choice=self.tool_choice,
            reasoning_effort=self.reasoning_effort,
        )

    def make_agent(self) -> Agent:
        print("Creating DemoAgent with model_name: ", self.model_name)
        return VLLMAgent(
            chat_model_args=self.make_chat_model_flags(),
            flags=self.make_flags(),
            prompt_txt=self.prompt_txt,
            save_dir=self.save_dir,
            action_parser_name=self.action_parser,
            coord_scale=self.coord_scale,
            prompt_sections=self.prompt_sections,
        )


class VLLMAgent(Agent):
    def __init__(
        self,
        chat_model_args: BaseModelArgs,
        flags: PromptFlags,
        prompt_txt: dict,
        max_retry: int = 3,
        save_dir: str = None,
        action_parser_name: str = "uitars",
        coord_scale: int | None = None,
        prompt_sections: list[str] | None = None,
    ):
        logging.info("Initializing vllmAgent with flags: %s", asdict(flags))
        self.chat_llm = chat_model_args.make_model()
        self.chat_model_args = chat_model_args
        self.max_retry = max_retry
        self.flags = flags
        self.action_set = flags.action.action_set.make_action_set()
        self._obs_preprocessor = dp.make_obs_preprocessor(flags.obs)
        self.action_parser = get_action_parser(action_parser_name, coord_scale)
        self.prompt_sections = (
            list(prompt_sections) if prompt_sections is not None else None
        )
        self.prompt_txt = prompt_txt
        self.save_dir = Path(save_dir) if save_dir is not None else None
        self.reset(seed=None)
        self.obs_history = []

    def obs_preprocessor(self, obs: dict) -> dict:
        return self._obs_preprocessor(obs)

    def get_action(self, obs: Any):

        self.obs_history.append(obs)
        self._save_som_coordinates(obs)
        main_prompt = VllmMainPrompt(
            action_set=self.action_set,
            obs_history=self.obs_history,
            actions=self.displayed_actions,  # in most cases same as self.actions, but in UItars we change the API, so displayed actions are the model native action calls, and actions are the browsergym native action calls
            thoughts=self.thoughts,
            flags=self.flags,
            prompt_txt=self.prompt_txt,  # pass the flags to the prompt
            client_type=self.chat_model_args.client_type,
            action_parser=self.action_parser,
            prompt_sections=self.prompt_sections,
        )

        system_prompt = SystemMessage(
            self.action_parser.render_system_prompt(
                self.prompt_txt.system_prompt, main_prompt.viewport
            )
            if self.prompt_txt.system_prompt is not None
            else dp.SystemPrompt().prompt
        )
        logging.info(f"The  prompt is: {str(main_prompt.prompt)}")
        # The chat models report each call's token usage to AgentLab's tracker,
        # but only while one is active; without one the counts are dropped and
        # summary_info.json has no stats.cum_input_tokens / cum_output_tokens.
        # Counted across every retry of this step; the totals also reach the
        # alignment EpisodeRecord, which reads a client that reports nothing
        # (0/0) as unknown.
        with tracking.set_tracker() as tracker:
            try:
                chat_messages = Discussion([system_prompt, main_prompt.prompt])
                ans_dict = retry(
                    self.chat_llm,
                    chat_messages,
                    n_retry=self.max_retry,
                    parser=main_prompt._parse_answer,
                )
                print("the ans_dict is", ans_dict)
                ans_dict["busted_retry"] = 0
                # inferring the number of retries, TODO: make this less hacky
                ans_dict["n_retry"] = (len(chat_messages) - 3) / 2
            except ParseError:
                ans_dict = dict(
                    action=None,
                    n_retry=self.max_retry + 1,
                    busted_retry=1,
                )
        stats = self.chat_llm.get_stats()
        stats.update(tracker.stats)  # input_tokens, output_tokens, cost
        stats["n_retry"] = ans_dict["n_retry"]
        stats["busted_retry"] = ans_dict["busted_retry"]

        self.actions.append(ans_dict["action"])
        if "displayed_action" in ans_dict:
            self.displayed_actions.append(ans_dict["displayed_action"])
        else:  # catch KeyError, this only happens for faulty parsing and hence None action anyways
            self.displayed_actions.append(ans_dict["action"])
        self.thoughts.append(ans_dict.get("think", None))

        agent_info = AgentInfo(
            think=ans_dict.get("think", None),
            chat_messages=chat_messages,
            stats=stats,
            extra_info={"chat_model_args": asdict(self.chat_model_args)},
        )
        return ans_dict["action"], agent_info

    def _save_som_coordinates(self, obs: dict):
        if self.save_dir is None:
            return
        save_som_coordinates(obs, step=len(self.obs_history) - 1, save_dir=self.save_dir)

    def reset(self, seed=None):
        self.seed = seed
        self.thoughts = []
        self.actions = []
        self.displayed_actions = []
        self.obs_history = []
