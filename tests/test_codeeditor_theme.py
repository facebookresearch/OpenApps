"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Tests for the Code Editor's appearance layer.

Two things are easy to break here and invisible when they break:

1. Theme swapping. ``code_editor.highlight`` is off by default, so there is no
   CodeMirror on the page and the editor shim owns ``setOption``. That shim's
   ``setOption`` used to be an empty function, which made the theme selector a
   decorative dropdown -- it fired, hit the no-op, and nothing changed.

2. CDN independence. Tailwind, DaisyUI and CodeMirror are all loaded from
   third-party CDNs. On a host without egress none of them arrive, and
   anything that depends on a Tailwind utility class silently disappears --
   the sidebar loses its width and the whole page renders as unstyled HTML.
   The inline <style> block is the only styling guaranteed to be present, so
   the layout and colours have to live there.
"""

import re
from pathlib import Path

import pytest
from hydra import compose, initialize
from starlette.testclient import TestClient

from open_apps.apps.codeeditor_app import main as codeeditor_main
from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task


@pytest.fixture(scope="module")
def client(tmpdir_factory):
    # App and DBs are process-wide singletons; reuse them if the start page
    # already serves the editor. Asked of the start page itself, not of
    # ``codeeditor_main.current_dir``: a module that configures the editor
    # app on its own (test_codeeditor_highlight) sets that without mounting
    # the editor here, and every request below would then 404.
    client = TestClient(app)
    if client.get("/codeeditor/").status_code != 200:
        # A dedicated temp dir, not the shared base temp other modules seed into.
        logs_dir = str(tmpdir_factory.mktemp("test_codeeditor_theme"))
        with initialize(version_base=None, config_path="../config/"):
            config = compose(config_name="config", overrides=[f"logs_dir={logs_dir}"])
        Path(config.logs_dir).mkdir(parents=True, exist_ok=True)
        Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
        initialize_routes_and_configure_task(config.apps)
    return TestClient(app)


@pytest.fixture(scope="module")
def editor_html(client):
    response = client.get("/codeeditor/")
    assert response.status_code == 200
    return response.text


@pytest.fixture(scope="module")
def editor_html_for_open_file(client):
    """The view an agent actually works in, with a file selected."""
    response = client.get("/codeeditor/script.py")
    assert response.status_code == 200
    return response.text


@pytest.fixture(scope="module")
def live_bg(client):
    """`--color-bg` of the theme the running app actually resolved.

    The app and its DBs are process-wide singletons, so whichever test module
    configures them first decides the theme. Hardcoding the VS Code palette
    here made these tests pass or fail on test *ordering* -- they are about the
    token block reaching the page, not about which theme is in it.
    """
    from open_apps.theme import resolve_theme

    return resolve_theme(codeeditor_main.app.config, "code_editor")["tokens"]["color-bg"]


# ---------------------------------------------------------------------------
# The default appearance is the VS Code palette
# ---------------------------------------------------------------------------

def test_editor_resolves_to_the_vscode_theme():
    from open_apps.theme import resolve_theme

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    theme = resolve_theme(config.apps, "code_editor")
    assert theme["name"] == "vscode_dark"
    assert theme["tokens"]["color-bg"] == "#1e1e1e"
    assert theme["tokens"]["color-surface"] == "#252526"


def test_per_app_theme_does_not_restyle_other_apps():
    """The editor opts in; todo keeps the global default."""
    from open_apps.theme import resolve_theme

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    assert resolve_theme(config.apps, "todo")["name"] == "default"


@pytest.mark.parametrize("selected", ["default", "dark", "mono", "solarized"])
def test_the_theme_sweep_still_moves_the_editor(selected):
    """`theme_default` must not survive an explicit selection.

    Against the real config, not a hand-built one: the behaviour depends on
    `apps/theme` defaulting to null in config.yaml, and a well-meaning edit
    back to `default` there would freeze the editor on vscode_dark for every
    cell of a theme sweep while every other app varied.
    """
    from open_apps.theme import resolve_theme

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config", overrides=[f"apps/theme={selected}"])
    assert resolve_theme(config.apps, "code_editor")["name"] == selected
    assert resolve_theme(config.apps, "todo")["name"] == selected


def test_default_font_is_monospace():
    """A proportional font (the old "Arial") does not read as a code editor."""
    from open_apps.theme import resolve_theme

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    font = resolve_theme(config.apps, "code_editor")["tokens"]["font-family"]
    assert "monospace" in font.lower()


def test_palette_reaches_the_rendered_page(editor_html):
    for colour in ["#1e1e1e", "#252526", "#d4d4d4", "#3c3c3c"]:
        assert colour in editor_html, f"{colour} missing from rendered CSS"


# ---------------------------------------------------------------------------
# Sidebar is visually distinct from the editor pane
# ---------------------------------------------------------------------------

def test_sidebar_has_its_own_surface(editor_html):
    """Both panes carry .main-content; without this they render as one slab."""
    assert "sidebar main-content" in editor_html
    assert "--sidebar-bg-color" in editor_html
    assert ".sidebar {" in editor_html


def test_sidebar_colour_differs_from_editor_pane():
    from open_apps.theme import resolve_theme

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    tokens = resolve_theme(config.apps, "code_editor")["tokens"]
    assert tokens["color-surface"] != tokens["color-bg"]


def test_file_rows_carry_semantic_classes(editor_html):
    """Hover/current cues must not depend on Tailwind's hover:bg-gray-700."""
    assert "file-row" in editor_html
    assert ".sidebar .file-row:hover" in editor_html


def test_row_colours_do_not_depend_on_tailwind(editor_html):
    """Tailwind's CDN injects at runtime and would win the cascade, so the
    editor would look different with and without egress."""
    # Scan class attributes only -- the stylesheet's comments mention these
    # utility names, and matching raw text would flag those instead.
    classes = " ".join(re.findall(r'class="([^"]*)"', editor_html))
    assert "hover:bg-gray-700" not in classes
    assert "bg-blue-800" not in classes


def test_current_file_is_marked(editor_html_for_open_file):
    assert "is-current" in editor_html_for_open_file


# ---------------------------------------------------------------------------
# Theme swapping works with highlight off (no CodeMirror on the page)
# ---------------------------------------------------------------------------

def test_highlight_is_off_so_no_codemirror_cdn_dependency():
    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    assert config.apps.code_editor.highlight is False


def test_set_option_is_no_longer_a_no_op(editor_html):
    """The regression: setOption used to be `function() {}`."""
    assert "setOption: function() {}" not in editor_html
    assert "window.applyTheme" in editor_html


def test_theme_selector_reaches_the_shim(editor_html):
    # The selector hands the editor the design theme's CodeMirror stylesheet
    # (picked by tone), so a live switch restyles the code pane too.
    assert "editor.setOption('theme', window.editorThemeFor(this.value))" in editor_html
    assert "window.OPENAPPS_EDITOR_THEMES" in editor_html


def test_every_selectable_theme_has_its_tokens_embedded(editor_html):
    """The selector must not offer a theme the page cannot render offline."""
    import json as _json
    import re as _re

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    offered = list(config.apps.code_editor.list_of_themes)

    match = _re.search(r"window\.OPENAPPS_THEMES = (\{.*?\});", editor_html, _re.S)
    assert match, "theme palettes were not embedded in the page"
    embedded = _json.loads(match.group(1))

    assert set(embedded) == set(offered)
    for name, tokens in embedded.items():
        assert tokens.get("color-bg"), f"{name} embedded with no colour tokens"


def test_theme_switch_needs_no_reload_or_network(editor_html):
    """Swapping is setProperty calls on :root -- no fetch, no reload."""
    assert "root.style.setProperty" in editor_html
    assert "window.applyTheme(this.value)" in editor_html


def test_configured_theme_is_applied_server_side(editor_html, live_bg):
    """First paint must already be themed, not flash then correct."""
    assert f"--color-bg: {live_bg};" in editor_html


# ---------------------------------------------------------------------------
# The page survives an unreachable CDN
# ---------------------------------------------------------------------------

def test_layout_utilities_have_local_fallbacks(editor_html):
    """Tailwind is a CDN fetch; these are the utilities the app depends on."""
    for rule in [".w-1\\/6", ".w-5\\/6", ".flex {", ".overflow-y-auto"]:
        assert rule in editor_html, f"no local fallback for {rule}"


def test_sidebar_width_survives_without_tailwind(editor_html):
    assert "width: 16.666667%" in editor_html


# ---------------------------------------------------------------------------
# Legacy appearance presets still have somewhere to land
# ---------------------------------------------------------------------------
#
# The `appearance` group is gone: it conflated global look with per-app
# structure, and the split sends five stems to `theme` and three to `layout`.
# Hydra cannot compose `apps/code_editor/appearance=<preset>` any more -- the
# directory does not exist -- so the compatibility contract moved to
# registry.migrate_appearance, which is what the MCP `appearance=` parameter
# and the docs migration table both go through.

@pytest.mark.parametrize(
    "preset", ["default", "dark_theme", "black_and_white", "colorblind_access"]
)
def test_legacy_presets_map_onto_a_composable_override(preset):
    """Each old editor preset still names a variant that composes today."""
    from open_apps.mcp import registry

    with pytest.deprecated_call():
        theme, layout = registry.migrate_appearance(preset)

    overrides = []
    if theme is not None:
        overrides.append(f"apps/theme={theme}")
    if layout is not None:
        overrides.append(f"apps/code_editor/layout={layout}")
    assert overrides, f"{preset} mapped to neither a theme nor a layout"

    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config", overrides=overrides)
    # The appearance-era colour keys are gone for good; colours are tokens now.
    assert "sidebar_background_color" not in config.apps.code_editor


def test_the_removed_group_is_not_silently_composable():
    """A stale `appearance=` override must fail loudly, not no-op.

    Hydra would otherwise be the only thing catching it, and a sweep that
    passes the old override would quietly run every job on the default look.
    """
    from hydra.errors import HydraException

    with pytest.raises((HydraException, Exception)):
        with initialize(version_base=None, config_path="../config/"):
            compose(
                config_name="config",
                overrides=["apps/code_editor/appearance=dark_theme"],
            )


# ---------------------------------------------------------------------------
# no_egress: the page must fetch nothing at all
# ---------------------------------------------------------------------------

def test_no_egress_flag_is_off_by_default():
    """Flipping it changes the look on a host that has egress."""
    with initialize(version_base=None, config_path="../config/"):
        config = compose(config_name="config")
    assert config.apps.code_editor.no_egress is False


def test_default_page_still_declares_its_cdn_dependencies(editor_html):
    """Guards the premise of the test below."""
    assert "https://" in editor_html


def test_no_egress_page_has_zero_external_references(tmp_path_factory):
    """Rendered with no_egress, nothing may point off-host."""
    import re as _re
    import subprocess
    import sys
    import textwrap

    # Run in a subprocess: the app and its DBs are process-wide singletons and
    # are already configured by the module fixture above.
    script = textwrap.dedent(
        """
        import sys
        from pathlib import Path
        from hydra import compose, initialize
        from starlette.testclient import TestClient
        from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task

        logs = sys.argv[1]
        with initialize(version_base=None, config_path="config"):
            cfg = compose(
                config_name="config",
                overrides=[f"logs_dir={logs}", "apps.code_editor.no_egress=true"],
            )
        Path(cfg.logs_dir).mkdir(parents=True, exist_ok=True)
        Path(cfg.databases_dir).mkdir(parents=True, exist_ok=True)
        initialize_routes_and_configure_task(cfg.apps)
        print(TestClient(app).get("/codeeditor/").text)
        """
    )
    logs = str(tmp_path_factory.mktemp("noegress"))
    out = subprocess.run(
        [sys.executable, "-c", script, logs],
        capture_output=True, text=True, cwd=".",
    )
    assert out.returncode == 0, out.stderr[-2000:]
    html = out.stdout

    # Same-origin absolute links are fine (TestClient renders its own base URL
    # as http://testserver/...); what must be gone is any third-party host.
    urls = _re.findall(r'(?:src|href)="((?://|https?://)[^"]*)"', html)
    external = [u for u in urls if "testserver" not in u]
    assert not external, f"no_egress page still fetches: {external}"
    # And it is still themed, i.e. the tokens carried the look.
    assert "--color-bg: #1e1e1e;" in html
    assert "width: 16.666667%" in html


# ---------------------------------------------------------------------------
# File tree icons
# ---------------------------------------------------------------------------

def test_rows_render_inline_svg_icons(editor_html):
    assert "<svg" in editor_html
    assert 'class="row-icon"' in editor_html


def test_no_unicode_triangle_carets_remain(editor_html):
    """The old caret was a filled U+25B6/U+25BC, blunt and over-angled."""
    assert "▶" not in editor_html
    assert "▼" not in editor_html


def test_chevron_rotates_instead_of_swapping_glyphs(editor_html):
    assert ".folder-row.is-expanded .folder-icon" in editor_html
    assert "rotate(90deg)" in editor_html
    assert "classList.toggle('is-expanded'" in editor_html


def test_folder_icons_are_not_buttons(editor_html):
    """They used to be Button(onclick="") wrappers, which put an unnamed
    button in the accessibility tree for every folder -- noise the agent has
    to read past."""
    import re as _re

    buttons = _re.findall(r"<button([^>]*)>(.*?)</button>", editor_html, _re.S)
    for attrs, body in buttons:
        if "<svg" in body:
            assert body.strip() != "", "icon-only button found in the tree"
            # An icon-only button has no accessible name unless it carries an
            # aria-label -- the window chrome's caption buttons do.
            text = _re.sub(r"<[^>]+>", "", body).strip()
            assert text or "aria-label=" in attrs, "button whose only content is an icon has no name"


def test_file_icon_does_not_change_the_links_accessible_name(editor_html):
    """The svg is aria-hidden, so the link's name stays the bare filename."""
    import re as _re

    links = _re.findall(r'<a[^>]*class="row-link[^"]*"[^>]*>(.*?)</a>', editor_html, _re.S)
    assert links, "no file links rendered"
    for body in links:
        assert 'aria-hidden="true"' in body
        text = _re.sub(r"<[^>]+>", "", body).strip()
        assert text and "<" not in text


# ---------------------------------------------------------------------------
# A chosen theme survives navigation
# ---------------------------------------------------------------------------

def test_theme_choice_survives_navigation(client, live_bg):
    """Regression: opening a folder snapped the look back to the startup theme.

    The token block lived only in app.hdrs, built once at startup, so any
    re-render served frozen tokens -- while the dropdown, which reads the live
    config, still showed the theme the user picked.
    """
    def tokens_of(path):
        html = client.get(path).text
        # The last :root block wins, and that is the per-request one. Only
        # :root blocks: the window chrome scopes the shell theme's tokens to
        # #oa-chrome, later in the page, and those are not the app's.
        block = re.findall(r":root\s*\{([^}]*)\}", html)[-1]
        return block.split("--color-bg:", 1)[1].split(";")[0].strip()

    assert tokens_of("/codeeditor/") == live_bg

    resp = client.post(
        "/codeeditor/update_config", json={"type": "theme", "value": "solarized"}
    )
    assert resp.json()["success"] is True

    # Every route that renders a page must reflect the new theme.
    for path in ["/codeeditor/", "/codeeditor/script.py", "/codeeditor/developing"]:
        assert tokens_of(path) == "#fdf6e3", f"{path} snapped back to the old theme"

    # And the selector agrees with what is rendered.
    assert 'value="solarized" selected' in client.get("/codeeditor/").text

    # Restore so later tests in this module see the configured default.
    client.post("/codeeditor/update_config", json={"type": "theme", "value": "vscode_dark"})
    assert tokens_of("/codeeditor/") == "#1e1e1e"


def test_editor_fits_the_window_without_tailwind(editor_html):
    """The editor's height came only from Tailwind's `h-[calc(100vh-12rem)]`,
    which is generated by a CDN script -- absent on a host with no egress, where
    the textarea collapsed to two rows. It is now sized in the app's own
    stylesheet, and leaves room for the window chrome's title bar and dock."""
    assert "h-[calc(100vh-12rem)]" not in editor_html
    assert "var(--oa-titlebar-h, 0px)" in editor_html
    assert "var(--oa-dock-space, 0px)" in editor_html
