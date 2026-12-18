"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Tests for the global window chrome: title bar, dock, agent cursor.

Three layers, cheapest first:

* ``inject`` -- the string surgery, on literal documents;
* ``ChromeMiddleware`` -- on a throwaway Starlette app, so what passes through
  untouched (JSON, htmx fragments, POSTs) is checked without the real server;
* the real server -- every app page carries the chrome, the window controls
  move the transient state, and none of it leaks into ``/desktop_all``.

The cursor's motion is JavaScript and is not exercised here; what is checked
is that the element ships with the configuration the script reads, and that it
is invisible to the accessibility tree.
"""

import re
from pathlib import Path

import pytest
from fasthtml.common import to_xml
from hydra import compose, initialize_config_dir
from hydra.core.global_hydra import GlobalHydra
from omegaconf import OmegaConf
from starlette.applications import Starlette
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from open_apps.chrome_middleware import ChromeMiddleware, ChromeParts, inject
from open_apps.theme import load_theme, render_theme_css
from open_apps.ui.chrome import (
    AgentCursor,
    ChromeApp,
    Dock,
    TitleBar,
    chrome_css,
    chrome_parts,
)

CONFIG_DIR = str((Path(__file__).resolve().parent.parent / "config").resolve())

APPS = [
    ChromeApp("todo", "OpenTodos", "/todo", "/assets/icons/real_icons/todo.svg"),
    ChromeApp("calendar", "OpenCalendar", "/calendar", "/assets/icons/real_icons/calendar.svg"),
    ChromeApp("maps", "OpenMaps", "/maps", "/assets/icons/real_icons/maps.svg"),
]


def compose_chrome(*overrides: str) -> dict:
    """``apps.chrome`` as the plain dict the renderer receives."""
    if GlobalHydra.instance().is_initialized():
        GlobalHydra.instance().clear()
    with initialize_config_dir(version_base=None, config_dir=CONFIG_DIR):
        cfg = compose(config_name="config", overrides=list(overrides))
    return OmegaConf.to_container(cfg.apps.chrome, resolve=True)


def parts(cfg=None, **kw) -> ChromeParts | None:
    args = dict(
        apps=APPS,
        current="todo",
        docked=["todo", "calendar", "maps"],
        running=[],
        maximized=False,
        form_factor="desktop",
        shell_tokens_css="",
    )
    args.update(kw)
    return chrome_parts(cfg if cfg is not None else compose_chrome(), **args)


def ids(markup: str) -> set[str]:
    return set(re.findall(r'data-testid="([^"]+)"', markup))


# --------------------------------------------------------------------------
# inject
# --------------------------------------------------------------------------

DOC = "<!doctype html><html lang=\"en\"><head><title>t</title></head><body><p>hi</p></body></html>"


class TestInject:
    def test_splices_head_body_and_html_attrs(self):
        out = inject(DOC, ChromeParts(head="<style>H</style>", body="<div>B</div>", html_attrs={"data-x": "1"}))
        assert out.startswith('<!doctype html><html data-x="1" lang="en">')
        assert "<style>H</style></head>" in out
        assert "<p>hi</p><div>B</div></body>" in out

    def test_fragment_is_left_alone(self):
        fragment = "<li>just a row</li>"
        assert inject(fragment, ChromeParts(head="H", body="B")) == fragment

    def test_last_body_close_wins(self):
        # A page can carry "</body>" inside a script; the document's own is last.
        doc = "<html><head></head><body><script>var s='</body>';</script></body></html>"
        out = inject(doc, ChromeParts(body="<i>B</i>"))
        assert out.endswith("<i>B</i></body></html>")
        assert "var s='</body>'" in out

    def test_missing_head_puts_styles_ahead_of_body_markup(self):
        out = inject("<html><body>x</body></html>", ChromeParts(head="<style/>", body="<b/>"))
        assert out == "<html><body>x<style/><b/></body></html>"

    def test_attribute_values_are_escaped(self):
        out = inject(DOC, ChromeParts(html_attrs={"data-x": '"><script>'}))
        assert "<script>" not in out.split("<head>")[0]


# --------------------------------------------------------------------------
# ChromeMiddleware on a minimal app
# --------------------------------------------------------------------------


def _mini_client(render):
    async def page(request):
        return HTMLResponse(DOC)

    async def data(request):
        return JSONResponse({"ok": True})

    async def post(request):
        return HTMLResponse(DOC)

    app = Starlette(routes=[Route("/page", page), Route("/data", data), Route("/post", post, methods=["POST"])])
    app.add_middleware(ChromeMiddleware, render=render)
    return TestClient(app)


class TestMiddleware:
    @pytest.fixture
    def client(self):
        return _mini_client(lambda target, status: ChromeParts(body=f"<b>{target} {status}</b>"))

    def test_full_page_gets_chrome_and_correct_length(self, client):
        response = client.get("/page")
        assert "<b>/page 200</b></body>" in response.text
        assert int(response.headers["content-length"]) == len(response.content)

    def test_json_passes_through(self, client):
        assert client.get("/data").json() == {"ok": True}

    def test_htmx_fragment_request_passes_through(self, client):
        assert "<b>" not in client.get("/page", headers={"HX-Request": "true"}).text

    def test_boosted_request_is_a_navigation(self, client):
        response = client.get("/page", headers={"HX-Request": "true", "HX-Boosted": "true"})
        assert "<b>/page 200</b>" in response.text

    def test_post_passes_through(self, client):
        assert "<b>" not in client.post("/post").text

    def test_target_keeps_the_query(self, client):
        assert "<b>/page?week=2026-08-24 200</b>" in client.get("/page?week=2026-08-24").text

    def test_render_failure_serves_the_page_without_chrome(self):
        def broken(target, status):
            raise RuntimeError("boom")

        response = _mini_client(broken).get("/page")
        assert response.status_code == 200
        assert response.text == DOC


# --------------------------------------------------------------------------
# Components and assembly
# --------------------------------------------------------------------------


class TestTitleBar:
    def test_mac_controls_are_named_posted_forms_in_mac_order(self):
        markup = to_xml(TitleBar(APPS[0], style="mac"))
        labels = re.findall(r'aria-label="(\w+) OpenTodos"', markup)
        assert labels == ["Close", "Minimize", "Maximize"]
        for action in ("close", "minimize", "maximize"):
            assert f'action="/chrome/{action}/todo"' in markup
        assert 'method="post"' in markup

    def test_windows_order_and_restore_when_maximized(self):
        markup = to_xml(TitleBar(APPS[0], style="windows", maximized=True))
        assert re.findall(r'aria-label="(\w+) OpenTodos"', markup) == ["Minimize", "Restore", "Close"]
        assert "is-windows" in markup


class TestDock:
    def test_items_hrefs_current_and_shortcuts(self):
        markup = to_xml(Dock(APPS, docked=["todo", "calendar"], running=[], current="calendar"))
        assert {"dock-desktop", "dock-todo", "dock-calendar", "dock-launcher"} <= ids(markup)
        assert re.search(r'<a[^>]*aria-current="page"[^>]*data-testid="dock-calendar"', markup)
        assert re.search(r'aria-keyshortcuts="Alt\+0"[^>]*data-testid="dock-desktop"', markup)
        assert re.search(r'aria-keyshortcuts="Alt\+2"[^>]*data-testid="dock-calendar"', markup)

    def test_running_app_without_a_slot_follows_a_separator(self):
        markup = to_xml(Dock(APPS, docked=["todo"], running=["maps"], current="maps", launcher=False))
        assert markup.index("dock-todo") < markup.index("oa-dock-sep") < markup.index('data-testid="dock-maps"')
        assert re.search(r'data-running="true"[^>]*data-testid="dock-maps"', markup)

    def test_unlabelled_dock_keeps_names_in_the_tree(self):
        markup = to_xml(Dock(APPS, docked=["todo"], running=[], current=None, labels=False))
        # The all-apps panel is a grid with room for names; only the row is bare.
        row = markup[: markup.index('id="oa-dock-panel"')]
        assert "oa-dock-label" not in row
        assert 'aria-label="OpenTodos"' in row

    def test_home_label_renames_the_way_back_but_not_its_test_id(self):
        markup = to_xml(Dock(APPS, docked=[], running=[], current="todo", home_label="Home"))
        assert re.search(r'<a[^>]*title="Home"[^>]*>', markup)
        assert "dock-desktop" in ids(markup)

    def test_unset_home_label_is_desktop_in_the_dock_language(self):
        markup = to_xml(Dock(APPS, docked=[], running=[], current="todo", language="german"))
        assert re.search(r'<a[^>]*title="Schreibtisch"[^>]*>', markup)
        explicit = to_xml(
            Dock(APPS, docked=[], running=[], current="todo", home_label="Home", language="german")
        )
        assert re.search(r'<a[^>]*title="Home"[^>]*>', explicit)

    def test_launcher_panel_lists_every_app_and_starts_closed(self):
        markup = to_xml(Dock(APPS, docked=[], running=[], current=None))
        panel_tag = re.search(r'<div[^>]*id="oa-dock-panel"[^>]*>', markup).group(0)
        assert re.search(r"\shidden(\s|>|=)", panel_tag)
        assert {f"dock-panel-{a.key}" for a in APPS} <= ids(markup)
        assert 'aria-expanded="false"' in markup


class TestCursor:
    def test_hidden_from_the_tree_and_configured_by_attributes(self):
        markup = to_xml(AgentCursor(show="always", glide_ms=180, click_ripple=False, label="Agent"))
        assert 'aria-hidden="true"' in markup
        assert 'data-show="always"' in markup and 'data-glide="180"' in markup
        assert 'data-ripple="false"' in markup and "Agent" in markup

    def test_unknown_values_fall_back(self):
        markup = to_xml(AgentCursor(show="sometimes", style="neon", glide_ms=-5, start="left"))
        assert 'data-show="auto"' in markup and "is-glow" in markup and 'data-glide="0"' in markup
        assert 'data-start="center"' in markup

    def test_start_position_comes_from_config(self):
        assert 'data-start="center"' in parts().body
        assert 'data-start="hidden"' in parts(compose_chrome("apps.chrome.cursor.start=hidden")).body


class TestChromeParts:
    def test_app_page_gets_titlebar_dock_cursor_and_reserved_space(self):
        result = parts()
        assert {"window-close", "dock", "agent-cursor"} <= ids(result.body)
        assert result.html_attrs["data-oa-titlebar"] == "mac"
        assert result.html_attrs["data-oa-dock"] == "reserve"
        assert result.html_attrs["data-oa-app"] == "todo"
        assert result.head.startswith("<style") and "oa-chrome-js" in result.body

    def test_desktop_has_no_titlebar_and_can_float_the_dock(self):
        result = parts(current=None, dock_overlay=True)
        assert 'id="oa-titlebar"' not in result.body
        assert result.html_attrs["data-oa-dock"] == "overlay"

    def test_none_variant_renders_nothing(self):
        assert parts(compose_chrome("apps/chrome=none")) is None

    def test_windows_variant(self):
        assert parts(compose_chrome("apps/chrome=windows")).html_attrs["data-oa-titlebar"] == "windows"

    def test_phone_has_no_titlebar(self):
        result = parts(form_factor="phone")
        assert 'id="oa-titlebar"' not in result.body
        assert "data-oa-titlebar" not in result.html_attrs

    def test_phone_has_no_cursor_unless_asked(self):
        assert 'id="oa-cursor"' not in parts(form_factor="phone").body
        assert 'id="oa-cursor"' in parts(form_factor="tablet").body
        opted_in = compose_chrome("apps.chrome.cursor.form_factors=[desktop,tablet,phone]")
        assert 'id="oa-cursor"' in parts(opted_in, form_factor="phone").body

    def test_maximized_hands_back_the_dock_space(self):
        assert "data-oa-maximized" in parts(maximized=True).html_attrs

    def test_dock_shelf_comes_with_the_dock_outside_its_layer(self):
        # Outside #oa-chrome so it paints in the app's tokens, like the title
        # bar; hidden from the tree because it is decoration.
        body = parts().body
        shelf = re.search(r'<div [^>]*id="oa-dock-shelf"[^>]*>', body)
        assert shelf and 'aria-hidden="true"' in shelf.group(0)
        assert shelf.start() < body.index('id="oa-chrome"')
        assert 'id="oa-dock-shelf"' not in parts(compose_chrome("apps.chrome.dock.enabled=False")).body

    def test_dock_shelf_is_drawn_only_where_space_is_reserved(self):
        css = chrome_css()
        assert "#oa-dock-shelf { display: none; }" in css
        shelf = re.search(r'html\[data-oa-dock="reserve"\]:not\(\[data-oa-maximized\]\) #oa-dock-shelf \{(.*?)\}', css, re.DOTALL)
        assert shelf and "position: fixed" in shelf.group(1)
        assert "height: var(--oa-dock-space)" in shelf.group(1)

    def test_cursor_colours_come_from_tokens_not_hexes(self):
        body = parts(compose_chrome("apps.chrome.cursor.colors=[color-primary,color-accent]")).body
        assert "--oa-cursor-a: var(--color-primary," in body

    def test_hostile_token_name_is_dropped(self):
        body = parts(compose_chrome("apps.chrome.cursor.colors=['x);background:url(evil']")).body
        assert "evil" not in body


def test_theme_tokens_can_be_scoped_to_a_subtree():
    css = render_theme_css(load_theme("meta"), selector="#oa-chrome")
    assert css.startswith("#oa-chrome {") and ":root" not in css


# --------------------------------------------------------------------------
# The real server
# --------------------------------------------------------------------------

# Apps visible by default. Not /uilibrary: its tile is disabled by default,
# so the chrome serves that page without naming it as the current app.
APP_PAGES = [
    "/todo", "/calendar", "/messages", "/maps", "/codeeditor", "/onlineshop", "/openbanking",
    "/files",
    "/contacts",
]


@pytest.fixture(scope="module")
def client(tmp_path_factory):
    from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task

    logs_dir = tmp_path_factory.mktemp("chrome_logs")
    if GlobalHydra.instance().is_initialized():
        GlobalHydra.instance().clear()
    with initialize_config_dir(version_base=None, config_dir=CONFIG_DIR):
        config = compose(config_name="config", overrides=[f"logs_dir={logs_dir}"])
    Path(config.logs_dir).mkdir(parents=True, exist_ok=True)
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    initialize_routes_and_configure_task(config.apps)
    return TestClient(app)


@pytest.fixture
def chrome_state():
    from open_apps.apps.start_page import main as start_page

    start_page.reset_chrome_state()
    yield start_page._chrome_state
    start_page.reset_chrome_state()


@pytest.mark.parametrize("route", APP_PAGES)
def test_every_app_page_has_the_chrome(client, route):
    html = client.get(route).text
    key = route.strip("/")
    assert f'data-oa-app="{key}"' in html
    assert {"window-close", "dock", "agent-cursor"} <= ids(html)
    assert re.search(rf'aria-current="page"[^>]*data-testid="dock-{key}"', html)


def test_start_page_has_dock_and_cursor_but_no_titlebar(client):
    html = client.get("/").text
    assert 'id="oa-dock"' in html and 'id="oa-cursor"' in html
    assert 'id="oa-titlebar"' not in html


def test_only_the_desktop_floats_the_dock(client):
    # The UI Library is not in the app inventory, so it has no ``current``
    # app either; it used to get the desktop's floating dock, and its last
    # controls sat under the dock with no reserved space to scroll them clear.
    def dock_mode(path):
        # From the <html> tag: the inlined stylesheet names both modes.
        return re.search(r'<html[^>]* data-oa-dock="(\w+)"', client.get(path).text).group(1)

    assert dock_mode("/") == "overlay"
    assert dock_mode("/uilibrary") == "reserve"


def test_scoring_endpoints_are_untouched(client):
    assert "oa-chrome" not in client.get("/todo_all").text
    assert "oa-chrome" not in client.get("/desktop_all").text


def test_visiting_marks_running_and_controls_move_state(client, chrome_state):
    client.get("/todo")
    assert chrome_state["running"] == ["todo"]
    assert re.search(r'data-running="true"[^>]*data-testid="dock-todo"', client.get("/calendar").text)

    response = client.post("/chrome/maximize/todo", headers={"referer": "http://testserver/todo"}, follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/todo")
    assert chrome_state["maximized"] == ["todo"]
    assert "data-oa-maximized" in client.get("/todo").text

    response = client.post("/chrome/minimize/todo", follow_redirects=False)
    assert response.headers["location"] == "/" and "todo" in chrome_state["running"]

    client.post("/chrome/close/todo", follow_redirects=False)
    assert "todo" not in chrome_state["running"] and chrome_state["maximized"] == []


def _dock_href(markup: str, key: str) -> str:
    return re.search(rf'<a href="([^"]*)"[^>]*data-testid="dock-{key}"', markup).group(1)


def test_dock_reopens_a_running_app_where_it_was_left(client, chrome_state):
    """Switching back to an app returns to its page, query and all, as macOS
    brings back a window rather than a fresh one."""
    client.get("/openbanking/accounts/0?view=ledger")
    html = client.get("/todo").text
    assert _dock_href(html, "openbanking") == "/openbanking/accounts/0?view=ledger"
    # The all-apps panel agrees with the dock.
    panel = html[html.index('id="oa-dock-panel"'):]
    assert 'href="/openbanking/accounts/0?view=ledger"' in panel


def test_the_app_on_screen_links_to_its_start(client, chrome_state):
    html = client.get("/openbanking/accounts/0").text
    assert _dock_href(html, "openbanking") == "/openbanking"


def test_closing_an_app_forgets_where_it_was(client, chrome_state):
    client.get("/openbanking/accounts/0")
    client.post("/chrome/minimize/openbanking", follow_redirects=False)
    assert _dock_href(client.get("/todo").text, "openbanking") == "/openbanking/accounts/0"
    client.post("/chrome/close/openbanking", follow_redirects=False)
    assert _dock_href(client.get("/todo").text, "openbanking") == "/openbanking"


def test_a_failed_page_is_not_where_an_app_reopens(client, chrome_state):
    """The status comes from the middleware; only a 200 is recorded, so the
    dock never reopens an app on an error page."""
    from open_apps.apps.start_page import main as start_page

    client.get("/openbanking/accounts/0")
    start_page.render_chrome("/openbanking/accounts/nope", 404)
    start_page.render_chrome("/openbanking/accounts/0/broken", 500)
    assert chrome_state["last_page"]["openbanking"] == "/openbanking/accounts/0"


def test_the_page_renderer_passes_the_status_and_query_to_the_chrome(client, chrome_state):
    """``render_page`` (what the middleware calls) stacks the document layer
    on the chrome; the chrome still gets the full target and the status."""
    from open_apps.apps.start_page import main as start_page

    page = start_page.render_page("/openbanking/accounts/0?tab=activity", 200)
    assert page is not None and "lang" in page.html_attrs
    start_page.render_page("/openbanking/accounts/nope", 404)
    assert chrome_state["last_page"]["openbanking"] == "/openbanking/accounts/0?tab=activity"


@pytest.mark.parametrize("referer", ["http://testserver//todo", "http://evil.example/todo", ""])
def test_maximize_never_redirects_off_the_app(client, chrome_state, referer):
    response = client.post("/chrome/maximize/todo", headers={"referer": referer}, follow_redirects=False)
    assert response.headers["location"] == "/todo"


def test_unknown_app_is_a_harmless_redirect(client, chrome_state):
    response = client.post("/chrome/close/nope", follow_redirects=False)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    assert chrome_state == {"running": [], "maximized": [], "last_page": {}}


def test_chrome_state_is_not_scoreable(client, chrome_state):
    client.get("/todo")
    assert set(client.get("/desktop_all").json()) == {"mode", "pinned", "units"}


def test_dock_follows_desktop_pins_and_exclusions(client, chrome_state):
    from open_apps.apps.start_page import main as start_page

    saved = list(start_page._desktop_state["pinned"])
    try:
        start_page._desktop_state["pinned"] = ["calendar"]
        markup = client.get("/").text
        dock = markup[markup.index('id="oa-dock"'):markup.index('id="oa-dock-panel"')]
        assert "dock-calendar" in dock and "dock-todo" not in dock
    finally:
        start_page._desktop_state["pinned"] = saved


def _oob_dock(markup: str) -> str:
    """The out-of-band dock in a pin response, up to its all-apps panel."""
    start = markup.index('id="oa-dock"')
    nav_open = markup.rindex("<nav", 0, start)
    assert 'hx-swap-oob="true"' in markup[nav_open:start + 200]
    return markup[nav_open:markup.index('id="oa-dock-panel"', start)]


def test_pin_toggle_swaps_a_fresh_dock_in_alongside_the_shell(client, chrome_state):
    """The dock is the desktop's pinned list, and it sits outside
    #desktop-shell, so a pin change has to send it back out of band --
    otherwise unpinning leaves the icon in the dock until a reload."""
    from open_apps.apps.start_page import main as start_page

    saved = list(start_page._desktop_state["pinned"])
    try:
        start_page._desktop_state["pinned"] = ["todo", "calendar"]
        unpinned = client.post("/desktop/pin/todo", headers={"HX-Request": "true"}).text
        assert 'id="desktop-shell"' in unpinned
        dock = _oob_dock(unpinned)
        assert "dock-calendar" in dock and "dock-todo" not in dock

        pinned = client.post("/desktop/pin/maps", headers={"HX-Request": "true"}).text
        dock = _oob_dock(pinned)
        assert "dock-calendar" in dock and "dock-maps" in dock
        # Renumbered with the pins: the shortcut follows the item, not the slot.
        assert re.search(r'aria-keyshortcuts="Alt\+2"[^>]*data-testid="dock-maps"', dock)
    finally:
        start_page._desktop_state["pinned"] = saved


def test_pin_toggle_sends_no_dock_when_the_desktop_draws_none(client, chrome_state, monkeypatch):
    from open_apps.apps.start_page import main as start_page

    monkeypatch.setattr(start_page, "_chrome_config", lambda: None)
    response = client.post("/desktop/pin/todo", headers={"HX-Request": "true"}).text
    client.post("/desktop/pin/todo", headers={"HX-Request": "true"})  # restore the pin
    assert 'id="desktop-shell"' in response and 'id="oa-dock"' not in response


def test_dock_script_binds_by_delegation_not_to_load_time_elements():
    """A swapped-in dock must work without re-binding: the all-apps button
    and the Alt+N shortcuts are resolved per event, never captured at load."""
    from open_apps.ui.chrome import chrome_js

    js = chrome_js()
    assert "initLauncher();" in js and "initShortcuts();" in js
    assert "new Map()" not in js  # the old load-time shortcut table
    assert 'document.getElementById("oa-dock")' in js[js.index("function initShortcuts"):]


@pytest.mark.parametrize("route", ["/", *APP_PAGES, "/codeeditor/script.py"])
def test_no_page_falls_back_to_fastHTML_page_title(client, route):
    # Not chrome, but checked here because this module already stands up the
    # whole server. BrowserGym reports every tab by its <title>, so the default
    # used to reach the agent's observation as the name of every page.
    titles = re.findall(r"<title>(.*?)</title>", client.get(route).text)
    assert titles and "FastHTML page" not in titles and "main-page" not in titles


# --------------------------------------------------------------------------
# Content language: the chrome speaks the session's (start page's) language
# --------------------------------------------------------------------------


class TestLanguage:
    def test_english_is_the_default_and_unchanged(self):
        markup = parts().body
        assert 'aria-label="Close OpenTodos"' in markup
        assert 'aria-label="Window controls"' in markup
        assert 'aria-label="Dock"' in markup
        assert ">Desktop<" in markup and ">All apps<" in markup

    def test_german_window_controls_and_dock(self):
        markup = parts(language="german").body
        assert 'aria-label="OpenTodos schließen"' in markup
        assert 'aria-label="OpenTodos minimieren"' in markup
        assert 'aria-label="OpenTodos maximieren"' in markup
        assert 'title="Schließen"' in markup
        assert 'aria-label="Fenstersteuerung"' in markup
        assert ">Schreibtisch<" in markup and ">Alle Apps<" in markup
        assert "Close OpenTodos" not in markup and ">All apps<" not in markup

    def test_mandarin_restore_and_unlabelled_dock(self):
        cfg = compose_chrome("apps.chrome.dock.labels=false")
        markup = parts(cfg, language="mandarin", maximized=True).body
        assert 'aria-label="还原OpenTodos"' in markup
        # Unlabelled, the names move to aria-label -- in the same language.
        assert 'aria-label="桌面"' in markup and 'aria-label="所有应用"' in markup

    def test_ids_and_routes_do_not_change_with_the_language(self):
        assert ids(parts().body) == ids(parts(language="german").body)
        assert re.findall(r'action="([^"]+)"', parts().body) == re.findall(
            r'action="([^"]+)"', parts(language="mandarin").body
        )


def _served(tmp_path_factory, name: str, *overrides: str) -> TestClient:
    """The real server under ``overrides`` (a fresh database dir each)."""
    from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task

    logs_dir = tmp_path_factory.mktemp(name)
    if GlobalHydra.instance().is_initialized():
        GlobalHydra.instance().clear()
    with initialize_config_dir(version_base=None, config_dir=CONFIG_DIR):
        config = compose(config_name="config", overrides=[f"logs_dir={logs_dir}", *overrides])
    Path(config.logs_dir).mkdir(parents=True, exist_ok=True)
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    initialize_routes_and_configure_task(config.apps)
    return TestClient(app)


def _chrome_block(html: str) -> str:
    """The token block scoped to the chrome layer (not chrome.css's own
    ``#oa-chrome { display: contents; }`` rule, which comes first)."""
    match = re.search(r"#oa-chrome \{(\s*--.*?)\}", html, flags=re.S)
    assert match, "no #oa-chrome token block"
    return match.group(1)


def test_served_pages_carry_lang_and_pico_theme(client):
    """English default: lang="en", and Pico pinned to the light palette
    rather than left to follow the host's prefers-color-scheme."""
    html = client.get("/todo").text
    assert re.search(r'<html lang="en" data-theme="light"', html)
    # The code editor's own default theme is vscode_dark.
    assert re.search(r'<html lang="en" data-theme="dark"', client.get("/codeeditor/").text)


@pytest.mark.parametrize("theme,bg", [("dark", "#121212"), ("challenging_font", "#ffffff")])
def test_dock_follows_a_selected_theme(tmp_path_factory, theme, bg):
    """apps/theme beats the shell's own light/dark Meta pair: the dock over a
    dark app is dark, and challenging_font reaches the dock's labels."""
    served = _served(tmp_path_factory, f"chrome_{theme}", f"apps/theme={theme}")
    for route in ("/", "/todo"):
        block = _chrome_block(served.get(route).text)
        assert f"--color-bg: {bg};" in block
        if theme == "challenging_font":
            assert "--font-family: 'OpenApps Script'" in block


def test_german_session_localizes_the_served_chrome(tmp_path_factory):
    served = _served(tmp_path_factory, "chrome_german", "apps/start_page/content=german",
                     "apps/todo/content=german")
    html = served.get("/todo").text
    assert re.search(r'<html lang="de"', html)
    assert 'aria-label="Fenstersteuerung"' in html and ">Schreibtisch<" in html
