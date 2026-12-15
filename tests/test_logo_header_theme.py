"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

An app's header logo follows the theme's icon set, as the dock does: the
greyscale icon under a ``bw`` theme (``mono``), so no hue survives in it.
"""

import contextlib
import io
import re
from pathlib import Path

import pytest
from hydra import compose, initialize_config_dir
from starlette.testclient import TestClient

from open_apps import config_dir
from open_apps.apps.calendar_app import main as calendar_main
from open_apps.apps.todo_app import main as todo_main

APPS = [(calendar_main, "/calendar", "calendar"), (todo_main, "/todo", "todo")]


def _logo(tmp_path: Path, module, route: str, theme: str) -> str:
    with initialize_config_dir(version_base=None, config_dir=str(config_dir())):
        config = compose(
            config_name="config", overrides=[f"logs_dir={tmp_path}", f"apps/theme={theme}"]
        )
    Path(config.databases_dir).mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        module.set_environment(config.apps)
    html = TestClient(module.app).get(route).text
    return re.search(r'<img src="([^"]+)" style="height: 2.5rem', html).group(1)


@pytest.mark.parametrize("module,route,icon", APPS)
@pytest.mark.parametrize("theme,icon_dir", [
    ("mono", "real_icons_bw"), ("default", "real_icons"), ("material", "real_icons"),
])  # fmt: skip
def test_the_header_logo_follows_the_theme_icon_set(tmp_path, module, route, icon, theme, icon_dir):
    assert _logo(tmp_path, module, route, theme) == f"/assets/icons/{icon_dir}/{icon}.svg"
