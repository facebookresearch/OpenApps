"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

Recently Deleted shows every row's Restore and Delete permanently whole, in
English and German, at the agent's 1280x800, on a tablet and at phone width.

A clipped control is still in the DOM, so markup tests pass while an agent
that reads the screenshot can't see it, or clicks the sliver that is left.
The bin's even column split once hid most of Restore ("Wiederherstellen" in
German, and in English too); on a tablet or a phone the two buttons side by
side ran past the window. Only layout shows that, so this is a browser test: the app
is served from ``TestClient`` through Playwright's request routing, with no
server process, and skips if no Chromium can start.
"""

from pathlib import Path

import pytest
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task

ORIGIN = "http://openapps.test"

CASES = {
    "english-1280": ([], (1280, 800)),
    "german-1280": (["apps/language=german"], (1280, 800)),
    "english-tablet": (["device=tablet"], (820, 1180)),
    "german-tablet": (["apps/language=german", "device=tablet"], (820, 1180)),
    "english-phone": (["device=phone"], (390, 844)),
    "german-phone": (["apps/language=german", "device=phone"], (390, 844)),
}

# Each row control's box against what is actually visible of it: the
# viewport cut down by every ancestor that clips (overflow other than
# visible). A scroll container counts as clipping: a control an agent has to
# scroll sideways to find is as good as missing.
VISIBLE_BOXES = """() => [...document.querySelectorAll('#files-content .fs-row-actions > *')].map(el => {
  const control = el.matches('form') ? el.querySelector('button') : el;
  const box = control.getBoundingClientRect();
  let left = 0, right = innerWidth;
  for (let a = control.parentElement; a; a = a.parentElement) {
    const s = getComputedStyle(a);
    if (s.overflowX !== 'visible') {
      const r = a.getBoundingClientRect();
      left = Math.max(left, r.left);
      right = Math.min(right, r.right);
    }
  }
  return {text: control.innerText.trim(), left: box.left, right: box.right, visibleLeft: left, visibleRight: right};
})"""


def _launch(playwright, playwright_api):
    # Sandbox off and one process: what Chromium needs to start on a
    # sandboxed macOS host. One page per browser in that mode.
    try:
        return playwright.chromium.launch(chromium_sandbox=False, args=["--no-sandbox", "--single-process", "--disable-gpu"])
    except playwright_api.Error as exc:
        pytest.skip(f"chromium won't start: {str(exc).splitlines()[0]}")


def _serve(client):
    def handle(route):
        request = route.request
        response = client.request(
            request.method,
            request.url.removeprefix(ORIGIN),
            headers={k: v for k, v in request.headers.items() if k.lower() != "host"},
            content=request.post_data_buffer,
            follow_redirects=False,
        )
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.content)

    return handle


@pytest.mark.slow
@pytest.mark.parametrize("case", list(CASES))
def test_bin_row_actions_are_not_clipped(tmp_path_factory, case):
    playwright_api = pytest.importorskip("playwright.sync_api")
    overrides, (width, height) = CASES[case]
    logs_dir = tmp_path_factory.mktemp("files_trash_layout")
    with initialize(version_base=None, config_path="../config/"):
        cfg = compose(config_name="config", overrides=[f"logs_dir={logs_dir}", *overrides])
    Path(cfg.databases_dir).mkdir(parents=True, exist_ok=True)
    initialize_routes_and_configure_task(cfg.apps)
    client = TestClient(app)

    with playwright_api.sync_playwright() as p:
        browser = _launch(p, playwright_api)
        try:
            page = browser.new_page(viewport={"width": width, "height": height})
            page.route(f"{ORIGIN}/**", _serve(client))
            page.goto(f"{ORIGIN}/files/recently-deleted")
            boxes = page.evaluate(VISIBLE_BOXES)
        finally:
            browser.close()

    assert boxes, "the seed's Recently Deleted should have rows"
    clipped = [b for b in boxes if b["left"] < b["visibleLeft"] - 0.5 or b["right"] > b["visibleRight"] + 0.5]
    assert clipped == [], f"{case}: clipped row actions {clipped}"
