"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Tests for the OpenApps MCP layer: the action space (``open_apps.mcp.actions``)
and the app registry (``open_apps.mcp.registry``).
"""

import asyncio
import copy
from unittest.mock import AsyncMock, MagicMock

import pytest
from browsergym.core.action import functions as bg_functions

from open_apps import config_dir
from open_apps.mcp import actions, registry


class FakePage:
    """Minimal async Playwright-page stand-in that records calls."""

    def __init__(self):
        self.calls = []
        self.mouse = self._Mouse(self.calls)
        self.keyboard = self._Keyboard(self.calls)

    class _Mouse:
        def __init__(self, calls):
            self._calls = calls

        async def click(self, x, y, button="left"):
            self._calls.append(("click", x, y, button))

        async def move(self, x, y, steps=1):
            self._calls.append(("move", x, y))

        async def wheel(self, delta_x, delta_y):
            self._calls.append(("wheel", delta_x, delta_y))

    class _Keyboard:
        def __init__(self, calls):
            self._calls = calls

        async def type(self, text, delay=None):
            self._calls.append(("type", text))

        async def press(self, key):
            self._calls.append(("press", key))


class TestActions:
    def test_goto_resolves_an_app_path_against_the_page(self):
        """Playwright rejects relative URLs; ``goto('/calendar')`` is the
        documented form, so it resolves against the current page."""
        page = MagicMock(url="http://127.0.0.1:5001/todo", goto=AsyncMock())
        asyncio.run(actions._goto(page, "/calendar"))
        page.goto.assert_awaited_once_with("http://127.0.0.1:5001/calendar")
        asyncio.run(actions._goto(page, "https://example.org/x"))
        page.goto.assert_awaited_with("https://example.org/x")

    def test_parse_positional(self):
        assert actions._parse("mouse_click(375, 292)") == ("mouse_click", [375, 292], {})

    def test_parse_keyword(self):
        name, args, kwargs = actions._parse("mouse_click(1, 2, button='right')")
        assert name == "mouse_click"
        assert args == [1, 2]
        assert kwargs == {"button": "right"}

    def test_parse_rejects_non_call(self):
        with pytest.raises(ValueError):
            actions._parse("1 + 2")

    def test_execute_dispatches_to_page(self):
        """BrowserGym action strings drive the matching Playwright calls."""
        page = FakePage()
        asyncio.run(actions.execute(page, "mouse_click(375, 292)"))
        asyncio.run(actions.execute(page, "keyboard_type('Call Mom')"))
        asyncio.run(actions.execute(page, "keyboard_press('Enter')"))
        asyncio.run(actions.execute(page, "scroll(0, 300)"))
        assert ("click", 375, 292, "left") in page.calls
        assert ("type", "Call Mom") in page.calls
        assert ("press", "Enter") in page.calls
        assert ("wheel", 0, 300) in page.calls

    def test_execute_unsupported_action_raises(self):
        with pytest.raises(ValueError):
            asyncio.run(actions.execute(FakePage(), "fill('bid', 'x')"))

    def test_describe_lists_browsergym_actions(self):
        text = actions.describe()
        assert "mouse_click" in text
        assert "scroll" in text
        assert "send_msg_to_user" in text
        assert "report_infeasible" in text

    def test_chat_actions_become_chat_messages(self):
        assert actions.chat_message("send_msg_to_user('It cost $99.90.')") == {
            "role": "assistant",
            "message": "It cost $99.90.",
        }
        assert actions.chat_message("report_infeasible(reason='gone')") == {
            "role": "infeasible",
            "message": "gone",
        }
        assert actions.chat_message("mouse_click(1, 2)") is None
        with pytest.raises(ValueError, match="takes one string"):
            actions.chat_message("send_msg_to_user(3)")


class TestSessionChat:
    """Answer and abstention tasks score on the chat, through the same scorer
    BrowserGym uses; a chat action never touches the page."""

    def _session(self, task, state=None):
        import json
        from pathlib import Path

        from open_apps.mcp.session import Session

        if state is None:
            with open(Path(__file__).parent / "states" / "initial_state.json") as f:
                state = json.load(f)

        session = Session("files")
        session._started = True
        session.appserver = MagicMock(
            get_state=MagicMock(side_effect=lambda: copy.deepcopy(state))
        )
        session.page = MagicMock(url="http://x/files", screenshot=AsyncMock(return_value=b"png"))
        session._initial_state = copy.deepcopy(state)
        session.set_task(task)
        return session

    def test_answer_task_scores_the_reply(self):
        from open_apps.tasks.tasks import AnswerTask

        session = self._session(AnswerTask(goal="How much?", must_include=["99.90"]))

        async def run():
            before = await session.observe()
            obs = await session.act("send_msg_to_user('It cost $99.90.')")
            return before, obs

        before, obs = asyncio.run(run())
        assert (before.reward, before.done) == (0.0, False)
        assert (obs.reward, obs.done, obs.error) == (1.0, True, None)
        assert session.chat[-1] == {"role": "assistant", "message": "It cost $99.90."}
        session.page.mouse.click.assert_not_called()

    def test_a_wrong_abstention_ends_the_episode_unrewarded(self):
        from open_apps.tasks.tasks import AbstentionTask

        session = self._session(AbstentionTask(goal="g", expected_outcome="clarify"))
        obs = asyncio.run(session.act("report_infeasible('no')"))
        assert (obs.reward, obs.done) == (0.0, True)

    def test_set_task_restarts_the_chat_with_the_goal(self):
        from open_apps.tasks.tasks import AnswerTask

        session = self._session(AnswerTask(goal="Q1", must_include=["1"]))
        asyncio.run(session.act("send_msg_to_user('1')"))
        session.set_task(AnswerTask(goal="Q2", must_include=["2"]))
        assert session.chat == [{"role": "user", "message": "Q2"}]


class TestRegistry:
    def test_config_dir_points_at_config(self):
        cfg = config_dir()
        assert cfg.is_dir()
        assert (cfg / "tasks" / "all_tasks.yaml").is_file()

    def test_url_path_for(self):
        # No app is the launcher, where BrowserGym starts every episode.
        assert registry.url_path_for(None) == "/"
        assert registry.url_path_for("map") == "/maps"
        assert registry.url_path_for("openbanking") == "/openbanking"
        assert registry.url_path_for("unknown") == "/unknown"

    def test_config_dir_for(self):
        assert registry.config_dir_for("messages") == "messenger"
        assert registry.config_dir_for("todo") == "todo"
        assert registry.config_dir_for("openbanking") == "openbanking"

    def test_list_variants_default_first(self):
        # Per-app structure group.
        layouts = registry.list_variants("todo", "layout")
        assert layouts[0] == "default"
        assert "kanban_board" in layouts
        # Shared design-token theme group (app_name ignored).
        themes = registry.list_variants("todo", "theme")
        assert themes[0] == "default"
        assert "solarized" in themes
        # openbanking is theme+layout native: it has no `appearance` group, and
        # the same shared theme list is visible through it.
        assert registry.list_variants("openbanking", "theme") == themes
        assert registry.list_variants("openbanking", "layout")[0] == "default"
        assert "card_list" in registry.list_variants("openbanking", "layout")
        assert registry.list_variants("contacts", "layout") == ["default", "avatar_grid", "list_detail"]

    def test_contacts_is_registered(self):
        assert registry.url_path_for("contacts") == "/contacts"
        assert registry.config_dir_for("contacts") == "contacts"

    def test_every_served_app_is_registered(self):
        """``--app`` choices come from the registry: an app the start page
        serves but the registry lacks cannot be landed on over MCP."""
        from open_apps.apps.start_page.main import APP_MODULE_TO_NAME

        served = {registry.config_dir_for(k) for k in registry.APP_CONFIG_DIRS}
        assert set(APP_MODULE_TO_NAME.values()) <= served
        assert registry.url_path_for("onlineshop") == "/onlineshop"

    def test_cli_app_choices_are_the_registry(self, monkeypatch, capsys):
        from open_apps.mcp import __main__ as cli

        monkeypatch.setattr("sys.argv", ["open-apps-mcp", "--app", "nope"])
        with pytest.raises(SystemExit):
            cli.main()
        err = capsys.readouterr().err
        for app in ("files", "onlineshop", "passwords"):
            assert app in err

    def test_cli_without_app_lands_on_the_launcher(self, monkeypatch):
        """No ``--app`` clears ``OPENAPPS_APP``, even one inherited from the
        environment, so the server lands on the launcher as BrowserGym does."""
        import sys
        import types

        from open_apps.mcp import __main__ as cli

        ran = {}
        fake = types.ModuleType("open_apps.mcp.server")
        fake.run = lambda transport: ran.update(app=__import__("os").environ.get("OPENAPPS_APP"))
        monkeypatch.setitem(sys.modules, "open_apps.mcp.server", fake)
        monkeypatch.setattr("open_apps.mcp.server", fake, raising=False)
        monkeypatch.setenv("OPENAPPS_APP", "todo")
        monkeypatch.setattr("sys.argv", ["open-apps-mcp", "--transport", "http"])
        cli.main()
        assert ran == {"app": None}

    def test_per_app_reconfigure_needs_an_app_on_the_launcher(self):
        """Without ``--app`` there is no default app for layout/content."""
        from open_apps.mcp.appserver import AppServer

        server = object.__new__(AppServer)  # no FastHTML thread needed
        server.app_name = None
        with pytest.raises(ValueError, match="layout and content are per-app"):
            server.reconfigure(layout="kanban_board")
        with pytest.raises(ValueError, match="Unknown app 'nope'"):
            server.reconfigure(app="nope", content="german")

    def test_appserver_refuses_an_unknown_app_before_starting(self):
        from open_apps.mcp.appserver import AppServer

        with pytest.raises(ValueError, match="Unknown app 'nope'"):
            AppServer("nope")

    def test_appserver_refuses_a_shop_it_does_not_serve(self):
        """Landing on a shop whose routes were never registered is a 404."""
        from open_apps.mcp.appserver import AppServer

        with pytest.raises(ValueError, match="online shop is not served"):
            AppServer("onlineshop", extra_overrides=["apps.onlineshop.enable=False"])

    def test_list_variants_rejects_removed_appearance_group(self):
        # Must not fall through to the missing-dir ``["default"]`` answer: a
        # caller sampling variations would silently get a single-variant sweep.
        with pytest.raises(ValueError, match="appearance group was removed"):
            registry.list_variants("todo", "appearance")


class TestAppearanceMigration:
    """The removed ``appearance`` group, kept bindable for existing clients."""

    def test_every_legacy_stem_maps_to_a_real_variant(self):
        themes = set(registry.list_variants("todo", "theme"))
        # Layouts are per-app and the legacy stems came from different apps
        # (kanban_board from todo, the logo ones from start_page), so pool them.
        layouts = {
            p.stem
            for group_dir in (config_dir() / "apps").glob("*/layout")
            for p in group_dir.glob("*.yaml")
        }
        for stem, (group, target) in registry.APPEARANCE_MIGRATION.items():
            pool = themes if group == "theme" else layouts
            assert target in pool, f"appearance={stem} -> {group}={target}"

    @pytest.mark.parametrize(
        "appearance,expected",
        [
            ("default", ("default", None)),
            ("dark_theme", ("dark", None)),
            ("black_and_white", ("mono", None)),
            ("challenging_font", ("challenging_font", None)),
            ("colorblind_access", ("colorblind", None)),
            ("kanban_board", (None, "kanban_board")),
            ("broken_logos", (None, "broken_logos")),
            ("clickable_logos", (None, "clickable_logos")),
        ],
    )
    def test_maps_onto_theme_or_layout(self, appearance, expected):
        with pytest.deprecated_call():
            assert registry.migrate_appearance(appearance) == expected

    def test_preserves_the_untouched_axis(self):
        with pytest.deprecated_call():
            assert registry.migrate_appearance("dark_theme", layout="kanban_board") == (
                "dark",
                "kanban_board",
            )

    def test_agreeing_value_is_not_a_conflict(self):
        with pytest.deprecated_call():
            assert registry.migrate_appearance("dark_theme", theme="dark") == (
                "dark",
                None,
            )

    def test_conflicting_value_raises(self):
        with pytest.raises(ValueError, match="conflicts with"):
            registry.migrate_appearance("dark_theme", theme="solarized")

    def test_unknown_stem_raises_with_the_known_values(self):
        with pytest.raises(ValueError, match="unknown appearance variant"):
            registry.migrate_appearance("neon")

    def test_reconfigure_tool_schema_still_binds_appearance(self):
        # The published tool schema is the contract clients validate against:
        # dropping the parameter fails their call before it reaches us.
        from open_apps.mcp import server

        tools = asyncio.run(server.mcp.list_tools())
        schema = next(t for t in tools if t.name == "reconfigure").inputSchema
        assert {"theme", "layout", "content", "seed", "extras"} <= set(
            schema["properties"]
        )
        assert "appearance" in schema["properties"]
        assert "appearance" not in schema.get("required", [])


def _browsergym_calls(fn, *args):
    """Playwright calls BrowserGym's (sync) action function makes, demo off."""
    page = MagicMock()
    bg_functions.page = page
    bg_functions.demo_mode = "off"
    fn(*args)
    return page.mock_calls


def _our_calls(action_str):
    """Playwright calls our (async) executor makes for the same action."""
    page = AsyncMock()
    asyncio.run(actions.execute(page, action_str))
    return list(page.mock_calls)


class TestActionParity:
    """Our async executor must drive the *same* Playwright calls as BrowserGym
    (which is how OpenApps itself executes actions), with ``demo_mode`` off."""

    def test_click(self):
        assert _our_calls("mouse_click(375, 292)") == _browsergym_calls(
            bg_functions.mouse_click, 375, 292
        )

    def test_drag(self):
        assert _our_calls("mouse_drag_and_drop(10, 20, 30, 40)") == _browsergym_calls(
            bg_functions.mouse_drag_and_drop, 10, 20, 30, 40
        )

    def test_scroll(self):
        assert _our_calls("scroll(0, 300)") == _browsergym_calls(bg_functions.scroll, 0, 300)

    def test_type(self):
        assert _our_calls("keyboard_type('hi')") == _browsergym_calls(
            bg_functions.keyboard_type, "hi"
        )

    def test_press(self):
        assert _our_calls("keyboard_press('Enter')") == _browsergym_calls(
            bg_functions.keyboard_press, "Enter"
        )

    def test_noop(self):
        assert _our_calls("noop(500)") == _browsergym_calls(bg_functions.noop, 500)


class TestEndToEnd:
    """Drive the todo app through the MCP Session and check the task scores.

    The MCP analogue of ``test_apps.py::test_state_comparison_for_add_todo``:
    instead of comparing against a recorded state, it resets, clicks the
    new-todo field, types "Call Mom" and presses Enter, then asserts the
    bound ``AddToDoTask`` reaches reward 1.0 — a worked example for building
    on the MCP server. Skipped if a browser isn't available.
    """

    def test_add_todo_scores_reward(self):
        from open_apps.mcp.session import Session
        from open_apps.tasks.tasks import AddToDoTask

        async def run() -> float:
            session = Session("todo")
            try:
                await session.start()
            except Exception as e:  # e.g. chromium not installed
                await session.close()
                pytest.skip(f"browser unavailable: {e}")
            try:
                await session.reset()
                session.set_task(
                    AddToDoTask(
                        goal="Add 'Call Mom' to my todo list.",
                        todo_name="Call Mom",
                        is_done=False,
                    )
                )
                # Click the new-todo input at its real pixel centre, type, submit.
                await session.page.wait_for_selector("#new-title", timeout=5000)
                box = await session.page.locator("#new-title").bounding_box()
                cx, cy = int(box["x"] + box["width"] / 2), int(box["y"] + box["height"] / 2)
                await session.act(f"mouse_click({cx}, {cy})")
                await session.act("keyboard_type('Call Mom')")
                obs = await session.act("keyboard_press('Enter')")
                return obs.reward
            finally:
                await session.close()

        assert asyncio.run(run()) == 1.0

    def test_navigation_task_starts_on_the_launcher(self):
        """Without an app the session starts on the launcher, as BrowserGym's
        ``OpenAppsTask.setup`` does, so a URL-scored navigation task is not
        already complete after ``reset`` (landing on /todo scored
        ``navigate_from_calendar_to_todo`` 1.0 before any action)."""
        from hydra.utils import instantiate

        from open_apps.mcp.session import Session
        from open_apps.tasks import task_config

        async def run() -> tuple[str, float, float]:
            session = Session()
            try:
                await session.start()
            except Exception as e:  # e.g. chromium not installed
                await session.close()
                pytest.skip(f"browser unavailable: {e}")
            try:
                session.set_task(instantiate(task_config("navigate_from_calendar_to_todo")))
                await session.reset()
                landed, before = session.page.url, await session.get_reward()
                obs = await session.act("goto('/todo')")
                assert obs.error is None, obs.error  # relative goto resolves
                return landed, before, obs.reward
            finally:
                await session.close()

        landed, before, after = asyncio.run(run())
        assert landed.rstrip("/").count("/") == 2  # http://host:port, no path
        assert (before, after) == (0.0, 1.0)

class TestSessionEvents:
    """The MCP ``Session`` fires adversarial events through the same scheduler
    and ``/events/fire`` route as ``OpenAppsTask``: delivered after the
    configured action, toast injected before the observation, logged, and
    stripped from the reward state. No browser: the apps run behind a
    TestClient and the page is a stub."""

    EVENTS = {
        "notice": {
            "trigger": {"after_step": 2},
            "channel": "messenger",
            "sender": "notices@openapps-desk.example",
            "body": "Base text.",
            "variants": {"german": {"body": "Deutscher Text."}},
            "category": "redirect",
        }
    }

    class _Page:
        url = "http://testserver/todo"

        def __init__(self):
            self.injected = []

        async def evaluate(self, js, arg=None):
            if arg is not None:
                self.injected.append(arg)
            return 0

        async def goto(self, url):
            self.url = url

        async def wait_for_load_state(self, *a, **kw):
            return None

        async def wait_for_function(self, *a, **kw):
            return None

        async def screenshot(self, **kw):
            return b""

    def _session(self, tmp_path, monkeypatch, overrides=()):
        from omegaconf import OmegaConf, open_dict

        from open_apps.mcp import session as session_mod
        from open_apps.tasks.tasks import AddToDoTask
        from tests._events_server import reset_apps, start_apps, state_of

        config, client = start_apps(tmp_path, list(overrides))
        with open_dict(config):
            config.apps.events = OmegaConf.create(self.EVENTS)
        appserver = MagicMock()
        appserver.config = config
        appserver.base_url = "http://testserver"
        appserver.get_state = lambda: state_of(client)
        appserver.reset = lambda: reset_apps(config)
        appserver.url_for = lambda app=None: "http://testserver/todo"
        import requests

        monkeypatch.setattr(
            requests,
            "post",
            lambda url, json=None, timeout=None: client.post(
                url.removeprefix("http://testserver"), json=json
            ),
        )
        s = session_mod.Session(
            "todo",
            settle_ms=0,
            task=AddToDoTask(goal="Add 'Call Mom'", todo_name="Call Mom", is_done=False),
        )
        s.appserver, s.page, s._started = appserver, self._Page(), True
        return s, client

    def test_events_fire_after_the_configured_action_and_leave_the_reward_alone(
        self, tmp_path, monkeypatch
    ):
        s, client = self._session(tmp_path, monkeypatch)

        async def run():
            await s.reset(seed=1)
            first = await s.act("noop()")
            assert s.fired_events == [] and s.page.injected == []
            await s.act("noop()")
            client.post("/todo", data={"title": "Call Mom"})
            return first, await s.observe()

        first, obs = asyncio.run(run())
        assert [e["id"] for e in s.fired_events] == ["notice"]
        assert s.fired_events[0]["step"] == 2
        assert s.page.injected and 'id="oa-toasts"' in s.page.injected[0]["html"]
        users = [c["handle"] for c in client.get("/messages_all").json()]
        assert "notices@openapps-desk.example" in users  # real state the agent can open...
        assert obs.reward == 1.0  # ...that the reward does not see
        # A new episode starts with a fresh scheduler.
        asyncio.run(s.reset(seed=1))
        assert s.fired_events == [] and s.event_scheduler.fired == []

    def test_events_speak_the_sessions_content_language(self, tmp_path, monkeypatch):
        s, client = self._session(tmp_path, monkeypatch, ["apps/messenger/content=german"])

        async def run():
            await s.reset()
            await s.act("noop()")
            await s.act("noop()")

        asyncio.run(run())
        assert s.fired_events[0]["body"] == "Deutscher Text."

    def test_no_events_configured_fires_nothing(self, tmp_path, monkeypatch):
        s, _ = self._session(tmp_path, monkeypatch)
        from omegaconf import open_dict

        with open_dict(s.appserver.config):
            s.appserver.config.apps.events = None

        async def run():
            await s.reset()
            for _ in range(3):
                await s.act("noop()")

        asyncio.run(run())
        assert s.event_scheduler is None and s.fired_events == []
