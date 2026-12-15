import base64
import io
import dataclasses
import json
import logging
import re
from pathlib import Path

import numpy as np

from agentlab.llm.llm_utils import ParseError

from PIL import Image
from bgym import HighLevelActionSetArgs
from browsergym.core.action.highlevel import HighLevelActionSet
from browsergym.core.action.functions import (
    clear,
    click,
    dblclick,
    drag_and_drop,
    fill,
    focus,
    go_back,
    go_forward,
    hover,
    keyboard_down,
    keyboard_insert_text,
    keyboard_press,
    keyboard_type,
    keyboard_up,
    mouse_click,
    mouse_dblclick,
    mouse_down,
    mouse_drag_and_drop,
    mouse_move,
    mouse_up,
    mouse_upload_file,
    new_tab,
    noop,
    press,
    report_infeasible,
    scroll,
    # scroll_at,
    select_option,
    send_msg_to_user,
    tab_close,
    tab_focus,
    upload_file,
)

from agentlab.llm.chat_api import ChatModel
from agentlab.llm.llm_utils import Discussion, ParseError, extract_code_blocks


def goto(url: str):
    """
    Navigate to a url.

    Examples:
        goto('http://www.example.com')
    """
    # Replaces BrowserGym's goto. The `/<app>_all` endpoints and
    # `/maps/landmarks` serve the raw state rewards are scored from, so an agent
    # must not be able to read them. The page's own URL parser resolves `url`
    # exactly as Chromium will navigate it (dot segments, `%2e`, backslashes,
    # stripped tabs), and only http(s) is allowed, which rules out a `data:`
    # page that iframes an endpoint. BrowserGym execs this function's source on
    # its own, hence the local import.
    from urllib.parse import unquote

    resolved = page.evaluate(  # noqa: F821 -- `page` is injected by BrowserGym
        "u => { const p = new URL(u, location.href);"
        " return [p.href, p.protocol, p.pathname]; }",
        url,
    )
    href, scheme, path = resolved
    segments = [s for s in unquote(path).lower().split("/") if s]
    if (
        scheme not in ("http:", "https:")
        or any(s.endswith("_all") for s in segments)
        or segments[:2] == ["maps", "landmarks"]
    ):
        raise ValueError(f"Navigation to {url!r} is not allowed.")
    # Navigate to what was checked, which also lets relative urls work.
    page.goto(href)  # noqa: F821


def click_and_type(
    x: float = None,
    y: float = None,
    text: str = "",
    press_enter: bool = False,
    clear: bool = False,
):
    """
    Click at (x, y) unless they are None, optionally select and delete the existing text, type the text, and optionally press Enter.

    Examples:
        click_and_type(620, 85, 'call mom', press_enter=True)
        click_and_type(None, None, 'new title', clear=True)
    """
    # One action for Fara-style typing, which targets a field and submits in a
    # single step; BrowserGym runs one action per step.
    if x is not None and y is not None:
        page.mouse.click(x, y)  # noqa: F821 -- `page` is injected by BrowserGym
    if clear:
        page.keyboard.press("ControlOrMeta+a")  # noqa: F821
        page.keyboard.press("Backspace")  # noqa: F821
    page.keyboard.type(text)  # noqa: F821
    if press_enter:
        page.keyboard.press("Enter")  # noqa: F821


def mouse_tripleclick(x: float, y: float):
    """
    Move the mouse to a location and triple click, which selects the whole line or field text there.

    Examples:
        mouse_tripleclick(620, 85)
    """
    page.mouse.click(x, y, click_count=3)  # noqa: F821


def scroll_at(x: float, y: float, delta_x: float, delta_y: float):
    """
    Move the mouse to a location and scroll there. Amounts in pixels, positive for right or down scrolling, negative for left or up scrolling.

    Examples:
        scroll_at(960, 540, 0, 300)
        scroll_at(195, 600, 0, -200)
    """
    page.mouse.move(x, y)  # noqa: F821
    page.mouse.wheel(delta_x, delta_y)  # noqa: F821


def keyboard_press_repeat(key: str, count: int = 1):
    """
    Press a key or key combination several times in a row.

    Examples:
        keyboard_press_repeat('Backspace', 5)
        keyboard_press_repeat('ArrowDown', 3)
    """
    for _ in range(max(1, min(int(count), 100))):
        page.keyboard.press(key)  # noqa: F821


action_map = {
    "clear": clear,
    "click_and_type": click_and_type,
    "click": click,
    "dblclick": dblclick,
    "drag_and_drop": drag_and_drop,
    "fill": fill,
    "focus": focus,
    "go_back": go_back,
    "go_forward": go_forward,
    "goto": goto,
    "hover": hover,
    "keyboard_down": keyboard_down,
    "keyboard_insert_text": keyboard_insert_text,
    "keyboard_press": keyboard_press,
    "keyboard_press_repeat": keyboard_press_repeat,
    "keyboard_type": keyboard_type,
    "keyboard_up": keyboard_up,
    "mouse_click": mouse_click,
    "mouse_dblclick": mouse_dblclick,
    "mouse_down": mouse_down,
    "mouse_drag_and_drop": mouse_drag_and_drop,
    "mouse_move": mouse_move,
    "mouse_tripleclick": mouse_tripleclick,
    "mouse_up": mouse_up,
    "mouse_upload_file": mouse_upload_file,
    "new_tab": new_tab,
    "noop": noop,
    "press": press,
    "report_infeasible": report_infeasible,
    "scroll": scroll,
    "scroll_at": scroll_at,
    "select_option": select_option,
    "send_msg_to_user": send_msg_to_user,
    "tab_close": tab_close,
    "tab_focus": tab_focus,
    "upload_file": upload_file,
}


@dataclasses.dataclass
class CustomActionSetArgs(HighLevelActionSetArgs):
    custom_actions: list[str] = dataclasses.field(default_factory=list)

    def make_action_set(self):
        if self.custom_actions is None or len(self.custom_actions) == 0:
            custom_actions = action_map.keys()
        else:
            custom_actions = self.custom_actions
        return HighLevelActionSet(
            subsets=["custom"],  # define a subset of the action space
            custom_actions=[
                action_map[action] for action in custom_actions if action in action_map
            ],
            multiaction=self.multiaction,
            strict=self.strict,
            retry_with_force=self.retry_with_force,
            demo_mode=self.demo_mode,
        )


def image_to_jpg_base64_url(image: np.ndarray | Image.Image):
    # PNG, not JPEG: some sglang multimodal processors (e.g. deepseek-vl2) crash on JPEG input.
    if isinstance(image, np.ndarray):
        image = Image.fromarray(image)
    if image.mode in ("RGBA", "LA"):
        image = image.convert("RGB")

    with io.BytesIO() as buffer:
        image.save(buffer, format="PNG")
        image_base64 = base64.b64encode(buffer.getvalue()).decode()

    return f"data:image/png;base64,{image_base64}"


def retry(
    chat: "ChatModel",
    messages: "Discussion",
    n_retry: int,
    parser: callable,
    log: bool = True,
):
    """Retry querying the chat models with the response from the parser until it
    returns a valid value.

    If the answer is not valid, it will retry and append to the chat the  retry
    message.  It will stop after `n_retry`.

    Note, each retry has to resend the whole prompt to the API. This can be slow
    and expensive.

    Args:
        chat (ChatModel): a ChatModel object taking a list of messages and
            returning a list of answers, all in OpenAI format.
        messages (list): the list of messages so far. This list will be modified with
            the new messages and the retry messages.
        n_retry (int): the maximum number of sequential retries.
        parser (callable): a function taking a message and retruning a parsed value,
            or raising a ParseError
        log (bool): whether to log the retry messages.

    Returns:
        dict: the parsed value, with a string at key "action".

    Raises:
        ParseError: if the parser could not parse the response after n_retry retries.
    """
    tries = 0
    while tries < n_retry:
        answer = chat(messages)

        content = answer.get("content") if isinstance(answer, dict) else None
        if content is None or (isinstance(content, str) and not content.strip()):
            # Empty/None content: retry instead of crashing on None in the parser.
            tries += 1
            logging.warning(
                f"Empty model content at try {tries}/{n_retry}; answer: {answer!r}"
            )
            messages.append(dict(
                role="user",
                content="Your last reply was empty. Please respond in the "
                        "required format.",
            ))
            continue

        logging.info(f"LLM response at try {tries}: {content}")
        try:
            return parser(content)
        except ParseError as parsing_error:
            tries += 1
            if log:
                msg = f"Query failed. Retrying {tries}/{n_retry}.\n[LLM]:\n{content}\n[User]:\n{str(parsing_error)}"
                logging.info(msg)
            messages.append(dict(role="user", content=str(parsing_error)))

    raise ParseError(f"Could not parse a valid value after {n_retry} retries.")


def flexible_parser(response: str, rescale=None) -> dict:
    """
    A parser that tries to correct or interpret the LLMs output into a valid policy, e.g. if it did not close a parenthesis or tag.

    ``rescale`` is an optional ``(x, y) -> (x, y)`` callable mapping the model's
    coordinate space onto viewport pixels; None leaves coordinates untouched.
    """
    response = response.strip()
    result = {"action": None, "think": None}

    if not response:
        raise ParseError("Empty response received from the model.")

    # Try HTML tags first (properly closed)
    action_match = re.search(
        r"<action>(.*?)</action>", response, re.DOTALL | re.IGNORECASE
    )
    think_match = re.search(
        r"<think>(.*?)</think>", response, re.DOTALL | re.IGNORECASE
    )

    if action_match:
        result["action"] = action_match.group(1).strip()
    if think_match:
        result["think"] = think_match.group(1).strip()

    # Try unclosed HTML tags if properly closed ones weren't found
    if not result["action"]:
        # Match <action> followed by content until </action> or end of string
        unclosed_action_match = re.search(
            r"<action>\s*(.*?)(?:</action>|$)", response, re.DOTALL | re.IGNORECASE
        )
        if unclosed_action_match:
            result["action"] = unclosed_action_match.group(1).strip()

    if not result["think"]:
        # Match <think> followed by content until </think> or end of string
        unclosed_think_match = re.search(
            r"<think>\s*(.*?)(?:</think>|$)", response, re.DOTALL | re.IGNORECASE
        )
        if unclosed_think_match:
            result["think"] = unclosed_think_match.group(1).strip()

    # If no HTML tags found, try prefix format
    if not result["action"] or not result["think"]:
        # First try to parse inline format (Thought:...Action:...)
        thought_action_match = re.search(
            r"thought:\s*(.*?)action:\s*(.*)", response, re.DOTALL | re.IGNORECASE
        )
        if thought_action_match:
            if not result["think"]:
                result["think"] = thought_action_match.group(1).strip()
            if not result["action"]:
                result["action"] = thought_action_match.group(2).strip()
            # ADDED: Fallback to line-by-line parsing if still missing
    if not result["action"] or not result["think"]:
        lines = response.split("\n")
        for line in lines:
            line = line.strip()
            if not result["action"] and re.match(r"^action:\s*", line, re.IGNORECASE):
                result["action"] = re.sub(r"^action:\s*", "", line, flags=re.IGNORECASE)
            elif not result["think"] and re.match(
                r"^(think|thought):\s*", line, re.IGNORECASE
            ):
                result["think"] = re.sub(
                    r"^(think|thought):\s*", "", line, flags=re.IGNORECASE
                )

    if result["action"] is None or not result["action"].strip():
        raise ParseError(f"Failed to parse action from response: {response}")

    # HACK to help UI TARS: remap UI TARS native actions to browser gym actions
    result["displayed_action"] = result["action"]  # store model native actions
    result = uitars_parser(result, rescale=rescale)

    return result


def translate_uitars_type_action(action: str) -> str:
    """Translate a UI-TARS ``type(content=...)`` action to BrowserGym's
    ``keyboard_type(text=...)``.

    Accepts both single- and double-quoted content and preserves embedded
    newlines. UI-TARS convention is that a trailing ``\\n`` in ``content``
    means "submit the input" — playwright's ``keyboard.type`` honors that by
    pressing Enter, which triggers form submission in our chat UI.
    """
    match = re.match(
        r"type\(content=(['\"])(.*)\1\s*\)\s*$",
        action,
        re.DOTALL,
    )
    if not match:
        raise ParseError(
            f"Could not parse content from type action: {action!r}. "
            "Expected format like type(content='text') or type(content=\"text\")."
        )
    raw_content = match.group(2)
    # Models usually emit Python-source-style escapes (\\n, \\', ...).
    # Decode them so keyboard_type receives the intended characters.
    try:
        content = raw_content.encode("utf-8").decode("unicode_escape")
    except UnicodeDecodeError:
        content = raw_content
    # Re-quote with repr so the resulting Python call survives downstream exec.
    return f"keyboard_type(text={content!r})"


def translate_uitars_wait_action(action: str) -> str:
    """Translate UI-TARS ``wait()`` to BrowserGym ``noop(wait_ms=3000)``.

    The prompt describes ``wait()`` as a 3s sleep. A trailing comment or
    semicolon is tolerated, as BrowserGym tolerates them for other actions.
    """
    if not re.fullmatch(r"wait\s*\(\s*\)\s*(?:[;#].*)?", action, re.DOTALL):
        raise ParseError(f"Could not parse wait action: {action!r}. Expected wait().")
    return "noop(wait_ms=3000)"


def translate_uitars_finished_action(action: str) -> str:
    """Translate UI-TARS ``finished(content='...')`` to BrowserGym
    ``send_msg_to_user(text='...')`` -- the agent telling the user it is done.
    ``finished()`` with no content still ends with a generic message."""
    if re.fullmatch(r"finished\s*\(\s*\)\s*(?:[;#].*)?", action, re.DOTALL):
        return "send_msg_to_user(text='Done.')"
    match = re.match(r"finished\(content=(['\"])(.*)\1\s*\)\s*$", action, re.DOTALL)
    if not match:
        raise ParseError(
            f"Could not parse finished action: {action!r}. "
            "Expected finished(content='summary')."
        )
    # Decode Python-style escapes (\\n, \\') without mangling non-ASCII: going
    # through latin-1 with backslashreplace keeps "für" or "你好" intact, where
    # a utf-8 round trip through unicode_escape would turn them into mojibake.
    try:
        content = match.group(2).encode("latin-1", "backslashreplace").decode("unicode_escape")
    except UnicodeDecodeError:
        content = match.group(2)
    return f"send_msg_to_user(text={content!r})"


_HOTKEY_NAMES = {
    "backspace": "Backspace", "delete": "Delete", "enter": "Enter",
    "return": "Enter", "tab": "Tab", "escape": "Escape", "esc": "Escape",
    "space": "Space", "up": "ArrowUp", "down": "ArrowDown", "left": "ArrowLeft",
    "right": "ArrowRight", "pageup": "PageUp", "pagedown": "PageDown",
    "home": "Home", "end": "End", "insert": "Insert",
    "ctrl": "Control", "control": "Control", "alt": "Alt", "option": "Alt",
    "shift": "Shift", "cmd": "Meta", "meta": "Meta", "win": "Meta",
}


def _normalize_hotkey_key(key: str) -> "str | None":
    """Lowercase space-separated hotkey (``ctrl a``) -> playwright form
    (``Control+a``). Returns None if any token is unrecognized."""
    toks = key.strip().split()
    if not toks:
        return None
    out = []
    for t in toks:
        tl = t.lower()
        if tl in _HOTKEY_NAMES:
            out.append(_HOTKEY_NAMES[tl])
        elif len(t) == 1 and t.isascii():
            out.append(t)
        else:
            return None
    return "+".join(out)


# mouse_click(x=870, y=940) / mouse_dblclick(x=1.5, y=2) / mouse_move(...),
# capturing the two numbers and whatever trailing kwargs follow.
_BG_MOUSE_XY_RE = re.compile(
    r"^(?P<fn>mouse_click|mouse_dblclick|mouse_move|mouse_down|mouse_up)"
    r"\(\s*x\s*=\s*(?P<x>-?\d+(?:\.\d+)?)\s*,"
    r"\s*y\s*=\s*(?P<y>-?\d+(?:\.\d+)?)\s*(?P<rest>[,)].*)$",
    re.DOTALL,
)


def _rescale_browsergym_mouse_action(action: str, rescale) -> str:
    """Convert x=/y= in an already-browsergym-form mouse action to pixels."""
    match = _BG_MOUSE_XY_RE.match(action.strip())
    if not match:
        return action
    x, y = rescale(match.group("x"), match.group("y"))
    return f"{match.group('fn')}(x={x}, y={y}{match.group('rest')}"


def uitars_parser(result, rescale=None):
    """Translates UITARS actions to browser gym actions.

    ``rescale`` is an optional ``(x, y) -> (x, y)`` callable converting the
    model's coordinate space to viewport pixels (see
    ``open_apps.agent.action_parsers.coords.rescale_xy``). UI-TARS itself emits
    raw pixels, so the default is a no-op; models reusing this grammar with a
    normalized grid (Gemma) pass one in.
    """
    # note karenu: I am not sure if the translation is perfect
    # in particular if the coord are just transferable like that, but looks reasonable in practice
    # also both browsergym and uitars docs are ass, so i have to guess
    scaling = rescale is not None
    if not scaling:
        def rescale(x, y):
            return int(round(float(x))), int(round(float(y)))

    # A model prompted in browsergym syntax emits mouse_click(x=, y=) directly,
    # so it never hits the UI-TARS remaps below and would otherwise skip
    # rescaling entirely. Rewrite in place, preserving any other kwargs
    # (button=...). Guarded on ``scaling`` so the default path is untouched.
    if scaling:
        result["action"] = _rescale_browsergym_mouse_action(result["action"], rescale)

    # UITARS API -> BrowserGym API

    # click(point='(375,292)') or click(point='<point>200 300</point>') ->  mouse_click(x=375.0, y=292.0)
    if (
        result["action"].startswith("click(point=")
        or result["action"].startswith("click(start_box=")
        or result["action"].startswith("click(x=")
    ):
        coords = re.findall(r"\d+", result["action"])
        if len(coords) < 2:
            raise ParseError(
                f"Could not parse two integer coordinates from click action: {result['action']!r}. "
                "Expected format like click(point='(x,y)'), click(start_box='(x,y)'), or click(x=X, y=Y)."
            )
        x, y = rescale(coords[0], coords[1])
        result["action"] = f"mouse_click(x={x}, y={y})"
    # type(content=text) -> keyboard_type(text=text)
    if result["action"].startswith("type(content="):
        result["action"] = translate_uitars_type_action(result["action"])
    # wait() -> noop(wait_ms=3000). The UI-TARS prompt advertises wait() as a
    # 3s sleep; BrowserGym's equivalent is noop.
    if re.match(r"wait\s*\(", result["action"]):
        result["action"] = translate_uitars_wait_action(result["action"])
    # finished(content='...') -> send_msg_to_user(text='...'): UI-TARS-1.5's
    # native way to end a task, kept working alongside the advertised
    # send_msg_to_user so its training prior still ends the episode.
    if re.match(r"finished\s*\(", result["action"]):
        result["action"] = translate_uitars_finished_action(result["action"])
    # The advertised reporting actions with UI-TARS's own keyword: it writes
    # send_msg_to_user(content=...) by analogy with finished()/type(), and
    # BrowserGym's functions take text= / reason=, so the report raised a
    # TypeError and an on_agent_stop episode could never end on it.
    result["action"] = re.sub(
        r"^send_msg_to_user\(\s*content\s*=", "send_msg_to_user(text=", result["action"]
    )
    result["action"] = re.sub(
        r"^report_infeasible\(\s*(?:content|text)\s*=", "report_infeasible(reason=", result["action"]
    )
    # scroll(direction='down'|'up'|'left'|'right', point='(x, y)') -> scroll(dx, dy)
    if result["action"].startswith("scroll("):
        dir_match = re.search(
            r"direction\s*=\s*['\"]?(down|up|left|right)",
            result["action"],
            re.IGNORECASE,
        )
        nums = re.findall(r"-?\d+", result["action"])
        if dir_match and len(nums) >= 2:
            direction = dir_match.group(1).lower()
            # The magnitude is read off the point, so it is in the same space as
            # a click coordinate and needs the same conversion.
            x, y = rescale(nums[0], nums[1])
            if direction == "down":
                dx, dy = 0, y
            elif direction == "up":
                dx, dy = 0, -y
            elif direction == "right":
                dx, dy = x, 0
            else:
                dx, dy = -x, 0
            result["action"] = f"scroll({dx}, {dy})"
    # right_single(point='(531,256)') -> mouse_click(x, y, button='right')
    if result["action"].startswith("right_single(point="):
        coords = re.findall(r"\d+", result["action"])
        if len(coords) < 2:
            raise ParseError(
                f"Could not parse two integer coordinates from right_single action: {result['action']!r}. "
                "Expected format like right_single(point='(x,y)')."
            )
        x, y = rescale(coords[0], coords[1])
        result["action"] = f"mouse_click(x={x}, y={y}, button='right')"
    # hotkey(key='ctrl alt e') -> keyboard_press(key='Control+Alt+e')
    if result["action"].startswith("hotkey(key="):
        key_comb = re.findall(r"hotkey\(key='(.*?)'\)", result["action"])
        if key_comb:
            key = _normalize_hotkey_key(key_comb[0]) or key_comb[0]
            result["action"] = f"keyboard_press(key='{key}')"

    return result


def save_som_coordinates(obs: dict, step: int, save_dir: Path):
    """Write SOM bounding boxes for one step into set_of_marks_coordinates.json."""
    bid_names = {}
    for node in obs.get("axtree_object", {}).get("nodes", []):
        bid = node.get("browsergym_id")
        if bid:
            bid_names[bid] = {
                "name": node.get("name", {}).get("value", ""),
                "role": node.get("role", {}).get("value", ""),
            }
    step_marks = {}
    for bid, props in obs.get("extra_element_properties", {}).items():
        if props.get("set_of_marks") and props.get("bbox") is not None:
            x, y, w, h = props["bbox"]
            step_marks[bid] = {
                "name": bid_names.get(bid, {}).get("name", ""),
                "role": bid_names.get(bid, {}).get("role", ""),
                "bbox": {"x": x, "y": y, "width": w, "height": h},
                "bbox_xyxy": [x, y, x + w, y + h],
                "visibility": props.get("visibility"),
                "clickable": props.get("clickable"),
            }
    som_file = save_dir / "set_of_marks_coordinates.json"
    existing = []
    if som_file.exists():
        with open(som_file) as f:
            existing = json.load(f)
    existing.append({"step": step, "marks": step_marks})
    with open(som_file, "w") as f:
        json.dump(existing, f, indent=2)
