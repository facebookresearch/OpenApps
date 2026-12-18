"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The text colours of the swept themes read on their own backgrounds: WCAG AA,
4.5:1, for every token the apps use as ink, against the page and the surface.
A theme that fails it turns a variation into a test of whether the agent can
see the label at all.
"""

import pytest
import yaml

from open_apps import config_dir

#: The themes a leaderboard sweep covers beyond the long-standing three
#: (default, dark, challenging_font). Add a theme here once it meets the bar.
THEMES = ["mono", "material"]
INK = ["color-fg", "color-muted", "color-primary", "color-accent", "color-danger"]
GROUNDS = ["color-bg", "color-surface"]


def _luminance(hex_colour: str) -> float:
    h = hex_colour.lstrip("#")
    channels = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    light, dark = sorted([_luminance(a), _luminance(b)], reverse=True)
    return (light + 0.05) / (dark + 0.05)


def test_contrast_matches_known_values():
    assert contrast("#000000", "#ffffff") == pytest.approx(21.0)
    assert contrast("#767676", "#ffffff") == pytest.approx(4.54, abs=0.01)


@pytest.mark.parametrize("theme", THEMES)
@pytest.mark.parametrize("ink", INK)
@pytest.mark.parametrize("ground", GROUNDS)
def test_every_ink_token_reads_on_the_backgrounds(theme, ink, ground):
    tokens = yaml.safe_load((config_dir() / "apps" / "theme" / f"{theme}.yaml").read_text())["tokens"]
    ratio = contrast(tokens[ink], tokens[ground])
    assert ratio >= 4.5, f"{theme}: {ink} {tokens[ink]} on {ground} {tokens[ground]} is {ratio:.2f}:1"
