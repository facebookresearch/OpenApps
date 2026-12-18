"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""Clicking Edit on a todo moves focus to the edit form's title field.

In the list layout the edit form opens in the card's footer, below all fifteen
seed items. At the laptop viewport (1280x800) that is off screen, and nothing
had focus, so clicking Edit changed nothing an agent could see in its next
screenshot. Each layout's form now carries ``autofocus`` on its title, which
htmx honours on swapped content: it focuses the field, and a focus scrolls the
field into view. That is also what a real form does, and it means an agent's
next ``type`` lands in the field whether or not it clicks it first.
"""

import re
from pathlib import Path

import pytest
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.todo_app import main as todo_main
from open_apps.state import get_current_state

LAYOUTS = ["default", "kanban_board", "grouped_sections"]
VIEWPORT = {"width": 1280, "height": 800}  # the laptop device's viewport
TODO_ID = 0  # "Visit grandma": the first row, farthest from the list's footer form
NEW_TITLE = "Visit grandma on Sunday"


def _open_page(playwright, playwright_api):
    """A Chromium page at the laptop viewport: default flags, else the flags
    Chromium needs in some sandboxes. Skips if neither launches.

    Chromium only, unlike ``test_todo_toggle.open_any_browser``: whether a
    focus scrolls the field into view is engine behaviour, and Chromium is
    the engine agents see."""
    errors = []
    for kwargs in (
        {},
        {"chromium_sandbox": False, "args": ["--no-sandbox", "--single-process", "--disable-gpu"]},
    ):
        browser = None
        try:
            browser = playwright.chromium.launch(**kwargs)
            return browser, browser.new_page(viewport=VIEWPORT)
        except playwright_api.Error as exc:
            errors.append(str(exc).splitlines()[0])
            if browser is not None:
                browser.close()
    pytest.skip("no usable chromium -- " + "; ".join(errors))


@pytest.mark.parametrize("layout", LAYOUTS)
def test_edit_form_autofocuses_its_title(tmp_path, layout):
    """The markup half, for hosts where no browser starts: the edit form's
    title input carries ``autofocus``, and it is the only element that does."""
    with initialize(version_base=None, config_path="../config/"):
        config = compose(
            config_name="config",
            overrides=[f"logs_dir={tmp_path}", f"apps/todo/layout={layout}"],
        )
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    todo_main.set_environment(config.apps)
    html = TestClient(todo_main.app).get(f"/todo/edit/{TODO_ID}").text
    assert html.count("autofocus") == 1
    title_input = re.search(r'<input[^>]*\bid="title"[^>]*>', html)
    assert title_input is not None
    assert "autofocus" in title_input.group(0)


def test_renaming_a_kanban_column_autofocuses_its_name(tmp_path):
    """Clicking a column's heading swaps in the same kind of one-field form;
    it gets the same focus, for the same reason."""
    with initialize(version_base=None, config_path="../config/"):
        config = compose(
            config_name="config",
            overrides=[f"logs_dir={tmp_path}", "apps/todo/layout=kanban_board"],
        )
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    todo_main.set_environment(config.apps)
    html = TestClient(todo_main.app).get("/todo/kanban/header/in_progress").text
    assert html.count("autofocus") == 1
    name_input = re.search(r'<input[^>]*\bautofocus\b[^>]*>', html)
    assert name_input is not None
    assert 'value="In Progress"' in name_input.group(0)


@pytest.mark.slow
@pytest.mark.parametrize("layout", LAYOUTS)
def test_clicking_edit_focuses_the_title_in_view(tmp_path_factory, layout):
    playwright_api = pytest.importorskip("playwright.sync_api")

    from tests.save_screenshots import launch_variation, stop_server

    runtime_dir = tmp_path_factory.mktemp(f"todo_edit_focus_{layout}")
    launcher, process = launch_variation(
        f"todo_edit_focus_{layout}", runtime_dir, overrides=[f"apps/todo/layout={layout}"]
    )
    try:
        base_url = launcher.web_app_url
        with playwright_api.sync_playwright() as p:
            browser, page = _open_page(p, playwright_api)
            try:
                page.goto(f"{base_url}/todo")
                page.click(f"#todo-{TODO_ID} .edit-btn")
                page.wait_for_selector("input#title")
                # htmx focuses [autofocus] when the swap settles, a beat after
                # the new form is in the DOM.
                page.wait_for_function("document.activeElement?.id === 'title'", timeout=3000)

                box = page.locator("input#title").bounding_box()
                inner_height = page.evaluate("window.innerHeight")
                assert box is not None
                assert 0 <= box["y"] and box["y"] + box["height"] <= inner_height, (
                    f"edit title at y={box['y']:.0f}..{box['y'] + box['height']:.0f}, "
                    f"outside the {inner_height}px viewport"
                )

                # No click on the field: the keys go where the focus is.
                # Select-all rather than End, which doesn't move the caret in
                # a text input on macOS.
                page.keyboard.press("ControlOrMeta+A")
                page.keyboard.type(NEW_TITLE)
                assert page.input_value("input#title") == NEW_TITLE
                page.click("#save-button")
                page.wait_for_function(
                    "sel => !document.querySelector(sel)", arg="input#title"
                )
            finally:
                browser.close()

        saved = next(t for t in get_current_state(base_url)["todo"] if t["id"] == TODO_ID)
        assert saved["title"] == NEW_TITLE
    finally:
        stop_server(launcher, process)
