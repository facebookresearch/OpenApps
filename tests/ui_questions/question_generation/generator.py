"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Generates multiple-choice questions from app state and Hydra config.

Usage:
    # From a running server
    questions = generate_questions_from_server("http://localhost:5011")

    # From a TestClient (in tests)
    questions = generate_questions_from_client(client, config)

    # From a saved state JSON file
    questions = generate_questions_from_state(state_dict, config_dict)
"""

import json
import random
from datetime import date
from pathlib import Path

import requests
from omegaconf import DictConfig, OmegaConf
from omegaconf.errors import InterpolationResolutionError

from tests.ui_questions.question_generation.templates import ALL_TEMPLATES, MCQuestion


def _fetch_state_from_server(base_url: str) -> dict:
    """Fetch current app state from a running OpenApps server."""
    state = {}
    endpoints = {
        "todo": "/todo_all",
        "calendar": "/calendar_all",
        "map": "/maps/landmarks",
        "messenger": "/messages_all",
        # The messenger stores handles; names come from here.
        "contacts": "/contacts_all",
    }
    for key, path in endpoints.items():
        try:
            resp = requests.get(base_url + path)
            resp.raise_for_status()
            state[key] = resp.json()
        except requests.exceptions.RequestException:
            state[key] = []
    return state


def _fetch_state_from_client(client) -> dict:
    """Fetch current app state from a Starlette TestClient."""
    state = {}
    endpoints = {
        "todo": "/todo_all",
        "calendar": "/calendar_all",
        "map": "/maps/landmarks",
        "messenger": "/messages_all",
        # The messenger stores handles; names come from here.
        "contacts": "/contacts_all",
    }
    for key, path in endpoints.items():
        resp = client.get(path)
        if resp.status_code == 200:
            state[key] = resp.json()
        else:
            state[key] = []
    return state


def _config_to_dict(config) -> dict:
    """Convert Hydra DictConfig to a plain dict, or pass through if already dict.

    Resolution is best-effort. A config composed outside a Hydra run has
    unresolvable interpolations in it (``logs_dir`` is ``${hydra:...}``), and
    no template reads those -- they want titles, layout and theme. Failing the
    whole conversion over an unrelated key would fall back to ``{}`` and
    silently disable every config-aware question, which is the failure mode
    this function exists to avoid.
    """
    if isinstance(config, DictConfig):
        try:
            return OmegaConf.to_container(config, resolve=True)
        except InterpolationResolutionError:
            return OmegaConf.to_container(config, resolve=False)
    return config if config else {}


def _get_app_config(config: dict, app_name: str) -> dict:
    """Extract the sub-config for a specific app."""
    # Normalize again rather than trusting the caller: the isinstance check
    # below is False for a DictConfig, so an un-normalized config would return
    # {} here and every config-aware template would quietly fall back to its
    # defaults instead of raising.
    config = _config_to_dict(config)
    apps_config = config.get("apps", config)
    apps_config = _config_to_dict(apps_config)
    key_map = {
        "todo": "todo",
        "calendar": "calendar",
        "messenger": "messenger",
        "map": "maps",
        "start_page": "start_page",
    }
    key = key_map.get(app_name, app_name)
    if isinstance(key, dict):
        return key
    return apps_config.get(key, {}) if isinstance(apps_config, dict) else {}


def generate_questions(
    state: dict,
    config: dict | None = None,
    seed: int = 42,
    apps: list[str] | None = None,
    current_month: tuple[int, int] | None = None,
) -> list[MCQuestion]:
    """
    Generate all questions from templates given app state and config.

    Args:
        state: Dict with keys like 'todo', 'calendar', 'messenger', 'map'
               (as returned by the /*_all endpoints).
        config: Hydra config dict (optional, used for appearance/content-aware questions).
        seed: Random seed for reproducible question generation.
        apps: List of app names to generate questions for. None = all.
        current_month: (year, month) tuple of the calendar month visible in the
            screenshot. Defaults to today's month — which matches the calendar
            app's default landing view, so the same value is correct for both
            screenshot and question generation when run together.

    Returns:
        List of MCQuestion instances.
    """
    # Every entry point funnels through here, so normalize in one place --
    # `generate_questions_from_state` used to hand a DictConfig straight to
    # the templates, which silently disabled everything that reads config.
    config = _config_to_dict(config) or {}
    rng = random.Random(seed)
    questions = []

    if current_month is None:
        today = date.today()
        current_month = (today.year, today.month)

    target_apps = apps or list(ALL_TEMPLATES.keys())

    for app_name in target_apps:
        templates = ALL_TEMPLATES.get(app_name, [])
        app_config = _get_app_config(config, app_name)

        for template_fn in templates:
            try:
                qs = template_fn(state, app_config, rng, current_month=current_month)
                questions.extend(qs)
            except (KeyError, IndexError, ValueError):
                continue

    return questions


def generate_questions_from_server(
    base_url: str,
    config: dict | None = None,
    seed: int = 42,
    apps: list[str] | None = None,
    current_month: tuple[int, int] | None = None,
) -> list[MCQuestion]:
    """Generate questions by fetching state from a running server."""
    state = _fetch_state_from_server(base_url)
    return generate_questions(state, config, seed, apps, current_month)


def generate_questions_from_client(
    client,
    config=None,
    seed: int = 42,
    apps: list[str] | None = None,
    current_month: tuple[int, int] | None = None,
) -> list[MCQuestion]:
    """Generate questions by fetching state from a Starlette TestClient."""
    state = _fetch_state_from_client(client)
    config_dict = _config_to_dict(config)
    return generate_questions(state, config_dict, seed, apps, current_month)


def generate_questions_from_state(
    state: dict,
    config: dict | None = None,
    seed: int = 42,
    apps: list[str] | None = None,
    current_month: tuple[int, int] | None = None,
) -> list[MCQuestion]:
    """Generate questions from a pre-loaded state dict (e.g., from a JSON file)."""
    return generate_questions(state, config, seed, apps, current_month)


# Committed baselines, kept in step with tests/save_screenshots.py's routes.
# The three shop entries predate the shop rewrite: there is no fashion or
# home_kitchen route any more, and the shop templates (templates.py) describe
# the old search-results page, so they need rewriting against
# onlineshop_electronics.png / onlineshop_apparel.png before being trusted.
APP_TO_SCREENSHOT = {
    "todo": "tests/reference_screenshots/default/todo.png",
    "calendar": "tests/reference_screenshots/default/calendar.png",
    "messenger": "tests/reference_screenshots/default/messages.png",
    "map": "tests/reference_screenshots/default/maps.png",
    "codeeditor": "tests/reference_screenshots/default/codeeditor.png",
    "start_page": "tests/reference_screenshots/default/start_page.png",
    "onlineshop_electronics": "tests/reference_screenshots/default/onlineshop_electronics.png",
    "onlineshop_fashion": "tests/reference_screenshots/default/onlineshop_fashion.png",
    "onlineshop_home_kitchen": "tests/reference_screenshots/default/onlineshop_home_kitchen.png",
}


def questions_to_json(questions: list[MCQuestion]) -> list[dict]:
    """Serialize a list of MCQuestion to JSON-friendly dicts."""
    return [
        {
            "question": q.question,
            "choices": q.choices,
            "correct": q.correct,
            "category": q.category,
            "app": q.app,
            "difficulty": q.difficulty,
            "formatted": q.format_as_prompt(),
            "screenshot_path": APP_TO_SCREENSHOT.get(q.app, ""),
        }
        for q in questions
    ]
