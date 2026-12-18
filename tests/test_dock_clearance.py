"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""The dock never sits on top of app content, in a real browser.

The dock is fixed to the bottom of the window, over every app. A computer-use
agent clicks where it sees a control in the screenshot; if that control is
drawn underneath the dock, the click lands on a dock icon instead -- it opens
another app, and the episode fails on a control that looked clickable. Two
reported cases: the Messenger message input and the Calendar invitees field,
both at the default 1280x800 laptop viewport.

Three properties, each checked on every app page:

* nothing of the app is drawn in the band the dock occupies -- the points
  there resolve to the window chrome, never to the app, so what an agent sees
  in that band is the dock and only the dock;
* a full-height app (Messenger's thread, Contacts, Passwords, Files, the code
  editor, Maps) fits above the dock: the page does not scroll, and its bottom
  controls are clickable as first rendered;
* every bottom control of a longer page can be scrolled clear of the dock --
  ``scrollIntoView`` honours the reserved space (Playwright scrolls this way
  before each click), and the control is then the element under its centre.

Layout is what is under test, so this needs Chromium (what BrowserGym
drives); it skips where Chromium cannot launch.
"""

import pytest

pytestmark = pytest.mark.slow

LAPTOP = {"width": 1280, "height": 800}

# Every app page with a chrome dock. The shop is left out: it is gated on
# Java 21 and a downloaded dataset (``open_apps.apps.availability``).
APP_PAGES = [
    "/todo",
    "/calendar",
    "/calendar/create_event",
    "/calendar/event/1",
    "/messages",
    "/messages/%2B15550100001/",
    "/maps",
    "/codeeditor/",
    "/files/Documents",
    "/contacts",
    "/contacts/new",
    "/passwords",
    "/passwords/new?kind=login",
    "/openbanking",
    "/openbanking/accounts/0",
    "/openbanking/send?from=3",
    "/uilibrary",
]

# Pages laid out to the window's height. Their bottom edge is the window's,
# so if they overflow, the overflow is exactly what the dock covers.
FULL_HEIGHT_PAGES = {
    "/messages/%2B15550100001/": "#msg-input",
    "/maps": "#map",
    "/codeeditor/": "#editor",
    "/files/Documents": ".fs-window",
    "/contacts": ".ct-window",
    "/passwords": ".pw-window",
}

# The last control on each longer page: the ones a dock can sit on.
BOTTOM_CONTROLS = [
    ("/messages/%2B15550100001/", "#msg-input"),
    ("/messages/%2B15550100001/", "button.msg-send"),
    ("/calendar/create_event", "#invitees"),
    ("/calendar/create_event", "#recurring"),
    ("/calendar/create_event", "form button[type=submit]"),
    ("/todo", "#new-title"),
    ("/contacts/new", "#ct-form button[type=submit]"),
    ("/passwords/new?kind=login", "#pw-form button[type=submit]"),
    ("/openbanking/accounts/0", "#ob-search"),
    ("/openbanking/send?from=3", "#ob-send-form button[type=submit]"),
]

# Whether the point is drawn by the app or by the window chrome.
_OWNER_AT = """([x, y]) => {
    const hit = document.elementFromPoint(x, y);
    if (!hit) return 'nothing';
    if (hit.closest('#oa-chrome, #oa-titlebar, #oa-dock-shelf')) return 'chrome';
    return hit.tagName.toLowerCase() + (hit.id ? '#' + hit.id : '') +
        (typeof hit.className === 'string' && hit.className ? '.' + hit.className.trim().split(/\\s+/)[0] : '');
}"""

# After scrolling the element into view: is it what a click at its centre hits?
_CLEAR_AT_CENTRE = """(el) => {
    el.scrollIntoView({block: 'nearest', inline: 'nearest'});
    const r = el.getBoundingClientRect();
    const hit = document.elementFromPoint(r.left + r.width / 2, r.top + r.height / 2);
    const name = (n) => !n ? 'nothing' : n.closest('#oa-chrome') ? 'the dock' :
        n.tagName.toLowerCase() + (n.id ? '#' + n.id : '');
    return hit && (hit === el || el.contains(hit)) ? 'clear' : name(hit);
}"""


def _open_chromium(playwright, playwright_api, viewport):
    """A Chromium page, sandboxed if it will start and unsandboxed if not (it
    refuses the sandbox on some macOS and CI hosts); skip if neither starts.

    One page for the whole module: with ``--single-process``, closing the
    last page takes the browser down with it."""
    errors = []
    for kwargs in (
        {},
        {"chromium_sandbox": False, "args": ["--no-sandbox", "--single-process", "--disable-gpu"]},
    ):
        try:
            browser = playwright.chromium.launch(**kwargs)
            return browser, browser.new_page(viewport=viewport)
        except playwright_api.Error as exc:
            errors.append(str(exc).splitlines()[0])
    pytest.skip("chromium will not launch: " + "; ".join(errors))


@pytest.fixture(scope="module")
def laptop_page(tmp_path_factory):
    playwright_api = pytest.importorskip("playwright.sync_api")
    from tests.save_screenshots import launch_variation, stop_server

    runtime_dir = tmp_path_factory.mktemp("dock_clearance")
    with playwright_api.sync_playwright() as p:
        browser, page = _open_chromium(p, playwright_api, LAPTOP)
        launcher, process = launch_variation("dock_clearance", runtime_dir, overrides=["device=laptop"])
        try:

            def open_page(path):
                page.goto(launcher.web_app_url + path, wait_until="load")
                assert page.evaluate("document.documentElement.dataset.oaDock") == "reserve", path
                return page

            yield open_page
        finally:
            browser.close()
            stop_server(launcher, process)


@pytest.mark.parametrize("path", APP_PAGES)
def test_nothing_of_the_app_is_drawn_under_the_dock(laptop_page, path):
    page = laptop_page(path)
    dock = page.locator("#oa-dock").bounding_box()
    width, height = LAPTOP["width"], LAPTOP["height"]
    # Across the band from the dock's top edge down, beside the dock and
    # through it (between icons, and on them).
    points = [
        (x, y)
        for y in (dock["y"] + 2, dock["y"] + dock["height"] / 2, height - 3)
        for x in (4, width / 4, dock["x"] + 3, width / 2, dock["x"] + dock["width"] - 3, width - 4)
    ]
    owners = {(round(x), round(y)): page.evaluate(_OWNER_AT, [x, y]) for x, y in points}
    assert {pt: o for pt, o in owners.items() if o != "chrome"} == {}


@pytest.mark.parametrize("path, selector", FULL_HEIGHT_PAGES.items())
def test_full_height_apps_fit_above_the_dock(laptop_page, path, selector):
    page = laptop_page(path)
    scroll_height = page.evaluate("document.scrollingElement.scrollHeight")
    assert scroll_height <= LAPTOP["height"], f"{path} overflows the window by {scroll_height - LAPTOP['height']}px"
    box = page.locator(selector).first.bounding_box()
    assert box["y"] + box["height"] <= page.locator("#oa-dock").bounding_box()["y"]


@pytest.mark.parametrize("path, selector", BOTTOM_CONTROLS)
def test_bottom_controls_scroll_clear_of_the_dock(laptop_page, path, selector):
    page = laptop_page(path)
    element = page.locator(selector).first
    assert element.evaluate(_CLEAR_AT_CENTRE) == "clear"
