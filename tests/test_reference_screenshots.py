"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
The committed reference screenshots stay usable as a baseline.

``tests/save_screenshots.py`` compares ``generated_screenshots/<variation>/<route>.png``
against ``reference_screenshots/<variation>/<route>.png``, by name. The set rotted once
already: routes were renamed (``code_editor`` -> ``codeeditor``, ``landing_page`` ->
``start_page``, ``messenger`` -> ``messages``) and three of five references silently
stopped being compared. These checks need no browser.
"""

from pathlib import Path

import pytest
from PIL import Image

from tests.save_screenshots import (
    DEFAULT_REFERENCE_DIR,
    ROUTES,
    VIEWPORT,
    build_variation_overrides,
)

ROUTE_NAMES = {route.name for route in ROUTES}
REFERENCES = sorted(DEFAULT_REFERENCE_DIR.glob("*/*.png"))


def test_default_has_a_reference_for_every_route():
    have = {p.stem for p in (DEFAULT_REFERENCE_DIR / "default").glob("*.png")}
    assert ROUTE_NAMES - have == set(), "capture these with save_screenshots.py --variation default"


def test_nothing_else_lives_in_the_reference_dir():
    # A stray file at the top level, or a nested folder, is never compared.
    stray = [
        p for p in DEFAULT_REFERENCE_DIR.rglob("*")
        if p.is_file() and p.parent.parent != DEFAULT_REFERENCE_DIR
    ]
    assert stray == []


@pytest.mark.parametrize("path", REFERENCES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_reference_is_a_route_and_variation_that_exist(path: Path):
    assert path.parent.name in build_variation_overrides(), "unknown variation"
    assert path.stem in ROUTE_NAMES, "unknown route: renamed or removed?"


@pytest.mark.parametrize("path", REFERENCES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_every_reference_has_the_capture_size(path: Path):
    # A different size can never match (compare_images reports a size mismatch).
    with Image.open(path) as image:
        assert image.size == (VIEWPORT["width"], VIEWPORT["height"])
