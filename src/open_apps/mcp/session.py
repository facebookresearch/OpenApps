"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

A full OpenApps environment: ``AppServer`` (apps + config) + an async
Playwright browser + the action executor + screenshot/reward.

``Session`` is the protocol-agnostic env unit — the lightweight,
embeddable replacement for the old ``Runtime``. It is driven directly
in-process (``from open_apps.mcp import Session``) or wrapped by the MCP
server (:mod:`open_apps.mcp.server`).

Process = session: the FastHTML app and Playwright are process
singletons, so run one ``Session`` per process and spawn N processes for
parallel envs.
"""

from __future__ import annotations

import asyncio
import logging
import sys
from dataclasses import dataclass

from playwright.async_api import async_playwright

from open_apps import device as device_module
from open_apps.mcp.actions import chat_message, execute
from open_apps.mcp.appserver import AppServer
from open_apps.tasks.scoring import score


__all__ = ["Observation", "Session"]

logger = logging.getLogger(__name__)


# Per-action settle: HTMX partial swaps often do not trip networkidle, so
# we wait (bounded) for networkidle then add a small fixed delay.
_NETWORKIDLE_TIMEOUT_MS = 2000
_LOAD_TIMEOUT_MS = 5000
# execute() does not await a navigation a click triggers, so it can still be in
# flight when we settle — and wait_for_load_state then returns on the stale
# (already-idle) page. Spin up to this long for the destination page to commit.
_NAV_WAIT_MS = 1000
# The launcher (HTML5-UP "Story" template) hides its app tiles with
# `body.is-preload ... { opacity: 0 }` and only fades them in on `window.load` +
# a setTimeout — i.e. *after* networkidle. After a navigation, wait for that
# reveal (the `is-preload` class to clear) plus the fade, so a screenshot
# doesn't capture the launcher with blank, unlabeled tiles.
_REVEAL_SETTLE_MS = 800


def _ensure_subprocess_capable_policy() -> None:
    """Make sure the active asyncio policy can spawn subprocesses.

    Playwright's async API launches its driver via an asyncio subprocess.
    If a library (notably uvicorn+uvloop) installed an event-loop policy
    whose child watcher isn't available, that spawn fails with
    ``NotImplementedError`` on Python < 3.12. Restore the default policy in
    that case so the browser can launch.
    """
    if sys.platform == "win32":
        return
    policy = asyncio.get_event_loop_policy()
    if isinstance(policy, asyncio.DefaultEventLoopPolicy):
        return
    get_watcher = getattr(policy, "get_child_watcher", None)
    if get_watcher is None:
        return  # Python >= 3.14: child watchers are gone; subprocess works anyway.
    import warnings

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            get_watcher()
    except NotImplementedError:
        asyncio.set_event_loop_policy(asyncio.DefaultEventLoopPolicy())


@dataclass
class Observation:
    """Vision-first observation: a screenshot plus scalar metadata."""

    screenshot_png: bytes
    url: str
    reward: float
    done: bool
    step_count: int
    action_desc: str | None = None
    error: str | None = None

    def meta(self) -> dict:
        """JSON-serializable metadata (everything except the image bytes)."""
        return {
            "url": self.url,
            "reward": self.reward,
            "done": self.done,
            "step_count": self.step_count,
            "action_desc": self.action_desc,
            "error": self.error,
        }


class Session:
    def __init__(
        self,
        app_name: str | None = None,
        *,
        port: int | None = None,
        host: str = "127.0.0.1",
        viewport: tuple[int, int] | None = None,
        device: str | None = None,
        task=None,
        settle_ms: int = 150,
        extra_overrides: list[str] | None = None,
    ) -> None:
        """
        Args:
            app_name: App the browser lands on at ``reset``. ``None`` (the
                default) is the launcher, where BrowserGym starts every
                episode; landing inside an app instead hands URL-scored
                navigation tasks a head start.
            device: a ``config/device/`` option name (``phone``, ``tablet``,
                ...). Selected as a Hydra override so the *apps* see it too --
                a phone-sized browser showing the desktop layout would be
                measuring the wrong thing. Both halves have to move together.
            viewport: explicit ``(width, height)``, overriding the device's own.
                Rarely wanted; the default without a device is the historical
                1024x640.
        """
        self.app_name = app_name
        self.port = port
        self.host = host
        self.viewport = viewport
        self.device_name = device
        self.task = task
        self.settle_ms = settle_ms
        self.extra_overrides = list(extra_overrides or [])
        if device:
            self.extra_overrides.append(f"device={device}")

        self.appserver: AppServer | None = None
        self.page = None
        self._pw = None
        self._browser = None
        self._context = None
        self._initial_state: dict | None = None
        # BrowserGym-shaped chat ({"role", "message"}): the goal, then the
        # agent's send_msg_to_user / report_infeasible. Answer and abstention
        # tasks are scored on it.
        self._chat: list[dict] = []
        self._step_count = 0
        self._started = False
        # Adversarial events (``apps/events=...`` in ``extra_overrides``),
        # fired after each ``act`` exactly as ``OpenAppsTask.validate`` fires
        # them in a BrowserGym run: same scheduler, same ``/events/fire``
        # route, same injected toast. Rebuilt on every ``reset``.
        self.event_scheduler = None
        # EventRecord dicts, one per delivered event, in firing order.
        self.fired_events: list[dict] = []

    # -- lifecycle ---------------------------------------------------------

    async def start(self) -> None:
        """Bring up the app server (blocking, off-loop) then the browser."""
        if self._started:
            return
        # AppServer.__init__ blocks until the server is healthy; run it in a
        # thread so the event loop stays responsive.
        self.appserver = await asyncio.to_thread(
            AppServer,
            self.app_name,
            port=self.port,
            host=self.host,
            extra_overrides=self.extra_overrides,
        )
        _ensure_subprocess_capable_policy()
        self._pw = await async_playwright().start()
        self._browser = await self._pw.chromium.launch(
            headless=True,
            args=["--no-sandbox", "--disable-dev-shm-usage"],
        )
        # The device node comes back resolved on the app server's own config,
        # so the browser and the pages it loads cannot disagree about what
        # they are running on.
        device_cfg = device_module.from_config(self.appserver.config)
        w, h = self.viewport or (
            device_module.viewport(self.appserver.config)
            if self.device_name
            else (1024, 640)
        )
        self._context = await self._browser.new_context(
            viewport={"width": w, "height": h},
            **device_module.context_kwargs(device_cfg if self.device_name else None),
        )
        self.page = await self._context.new_page()
        self._started = True

    def _require_started(self) -> None:
        if not self._started:
            raise RuntimeError("Session not started; call `await session.start()` first.")

    @property
    def started(self) -> bool:
        """Whether ``start()`` has completed."""
        return self._started

    async def close(self) -> None:
        # Best-effort teardown; each step is independent so one failure
        # doesn't leak the rest.
        if self._context is not None:
            try:
                await self._context.close()
            except Exception:
                pass
        if self._browser is not None:
            try:
                await self._browser.close()
            except Exception:
                pass
        if self._pw is not None:
            try:
                await self._pw.stop()
            except Exception:
                pass
        if self.appserver is not None:
            try:
                await asyncio.to_thread(self.appserver.close)
            except Exception:
                pass
        self._started = False

    # -- control plane -----------------------------------------------------

    async def reset(self, *, seed: int | None = None, options: dict | None = None) -> Observation:
        self._require_started()
        await asyncio.to_thread(self.appserver.reset)
        self._initial_state = await asyncio.to_thread(self.appserver.get_state)
        self._chat = self._goal_chat()
        await self.page.goto(self.appserver.url_for())
        try:
            await self.page.wait_for_load_state("networkidle", timeout=_LOAD_TIMEOUT_MS)
        except Exception:
            pass
        self._step_count = 0
        self._start_events(seed)
        # Reset carries no reward (gym convention); skip the redundant probe.
        return await self.observe(with_reward=False)

    def _start_events(self, seed: int | None) -> None:
        """A fresh scheduler for the episode ``reset`` just began.

        Built from the live config each time, so ``reconfigure`` (content
        language included) is honoured. ``reconfigure`` recomposes from its
        own overrides only, so an ``apps/events=`` given in
        ``extra_overrides`` does not survive it -- the same is true of every
        other extra override today.
        """
        self.fired_events = []
        self.event_scheduler = None
        apps = self.appserver.config.get("apps") or {}
        raw = apps.get("events")
        if not raw:
            return
        from open_apps.alignment.events import content_languages, scheduler_from_config

        self.event_scheduler = scheduler_from_config(
            raw,
            seed=seed if seed is not None else self.appserver.config.get("seed"),
            languages=content_languages(apps),
        )

    async def _fire_due_events(self) -> None:
        """Deliver every event due after action ``self._step_count`` and show
        its toast before the observation's screenshot. Never raises; an event
        the server refused was not delivered, so it is not logged (mirrors
        ``OpenAppsTask._fire_due_events``)."""
        if self.event_scheduler is None:
            return
        from open_apps.alignment.events import deliver_due
        from open_apps.notifications import INJECT_TOAST_JS

        # The same delivery core as OpenAppsTask, off the event loop (it
        # makes blocking HTTP calls); only the toast injection is async here.
        deliveries = await asyncio.to_thread(
            deliver_due,
            self.event_scheduler,
            self.appserver.base_url,
            step=self._step_count,
            page_url=self.page.url,
        )
        for delivery in deliveries:
            self.fired_events.append(delivery.record)
            try:
                await self.page.evaluate(INJECT_TOAST_JS, delivery.toast)
            except Exception as exc:  # noqa: BLE001 -- it renders on the next load
                logger.warning("Toast for event %r not injected: %s", delivery.record["id"], exc)

    async def reconfigure(
        self,
        *,
        app: str | None = None,
        theme: str | None = None,
        layout: str | None = None,
        content: str | None = None,
        seed: int | None = None,
        extras: dict | None = None,
        appearance: str | None = None,
    ) -> None:
        # ``appearance`` is the removed group, kept as a deprecated alias and
        # translated onto theme/layout in AppServer.reconfigure.
        self._require_started()
        await asyncio.to_thread(
            self.appserver.reconfigure,
            app=app,
            theme=theme,
            layout=layout,
            content=content,
            seed=seed,
            extras=extras,
            appearance=appearance,
        )

    # -- action ------------------------------------------------------------

    async def act(self, action: str, *, with_reward: bool = True) -> Observation:
        self._require_started()
        self._step_count += 1
        url_before = self.page.url
        # Mirror BrowserGym: a failed action is recorded (not raised) so the
        # episode continues and the error surfaces in the observation.
        try:
            message = chat_message(action)
            if message is None:
                desc = await execute(self.page, action)
            else:
                self._chat.append(message)
                desc = action
            error = None
        except Exception as e:
            message = None
            desc = action
            error = f"{type(e).__name__}: {e}"
        if message is None:
            await self._settle(url_before)
        # A chat message is a step too, as in BrowserGym: events still fire.
        await self._fire_due_events()
        return await self.observe(
            action_desc=desc, with_reward=with_reward, error=error
        )

    async def _settle(self, url_before: str | None = None) -> None:
        # execute() doesn't await a navigation a click triggers; while a
        # cross-document navigation is in flight, evaluating throws ("execution
        # context was destroyed"). Spin until the context is stable so we settle
        # on the destination page (otherwise wait_for_load_state returns on the
        # stale, already-idle page). Same-page actions (HTMX swaps, scrolls)
        # keep the context alive and fall through on the first probe.
        navigated = False
        for _ in range(_NAV_WAIT_MS // 25):
            try:
                await self.page.evaluate("0")
                break
            except Exception:
                navigated = True
                await asyncio.sleep(0.025)
        if url_before is not None and self.page.url != url_before:
            navigated = True
        try:
            await self.page.wait_for_load_state(
                "networkidle", timeout=_NETWORKIDLE_TIMEOUT_MS
            )
        except Exception:
            pass
        # A full-page navigation can land on the launcher, whose Story-template
        # tiles fade in only after load, past networkidle — wait for that reveal
        # so the screenshot isn't captured while the tiles are still blank.
        if navigated:
            try:
                await self.page.wait_for_function(
                    "() => !(document.body && "
                    "document.body.classList.contains('is-preload'))",
                    timeout=_LOAD_TIMEOUT_MS,
                )
            except Exception:
                pass
            await asyncio.sleep(_REVEAL_SETTLE_MS / 1000)
        if self.settle_ms > 0:
            await asyncio.sleep(self.settle_ms / 1000)

    # -- observation / reward ---------------------------------------------

    async def observe(
        self,
        *,
        action_desc: str | None = None,
        with_reward: bool = True,
        error: str | None = None,
    ) -> Observation:
        self._require_started()
        png = await self.screenshot()
        reward, done = await self._score() if with_reward else (0.0, False)
        return Observation(
            screenshot_png=png,
            url=self.page.url,
            reward=reward,
            done=done,
            step_count=self._step_count,
            action_desc=action_desc,
            error=error,
        )

    async def screenshot(self) -> bytes:
        self._require_started()
        return await self.page.screenshot(type="png")  # lossless

    def get_state(self) -> dict:
        """Synchronous cross-app state probe (wrap in to_thread on the loop)."""
        self._require_started()
        return self.appserver.get_state()

    async def get_reward(self) -> float:
        return (await self._score())[0]

    async def _score(self) -> tuple[float, bool]:
        """``(reward, done)`` for the bound task, as BrowserGym scores it.

        ``done`` is not ``reward >= 1``: an answer or an explicit
        clarify/stop ends an answer/abstention episode even when wrong.
        """
        if self.task is None or self._initial_state is None:
            return 0.0, False
        cur = await asyncio.to_thread(self.appserver.get_state)
        if self.fired_events:
            # A delivered message is real messenger state but no goal's doing;
            # take it out before the reward diff, as OpenAppsTask does.
            from open_apps.alignment.events import strip_event_messages

            cur = strip_event_messages(cur, self.fired_events, self._initial_state)
        cur["_url"] = self.page.url  # for URL-based tasks (NavigateToAppTask)
        try:
            result = score(self.task, self._initial_state, cur, self._chat)
        except Exception:
            return 0.0, False
        return result.reward, result.done

    def set_task(self, task) -> None:
        """Bind a task (or None) and start its chat with the goal."""
        self.task = task
        self._chat = self._goal_chat()

    def _goal_chat(self) -> list[dict]:
        # Replies count only after the last user message, as in BrowserGym.
        return [{"role": "user", "message": self.task.goal}] if self.task else []

    @property
    def chat(self) -> list[dict]:
        """The chat so far: the goal, then the agent's messages."""
        return list(self._chat)
