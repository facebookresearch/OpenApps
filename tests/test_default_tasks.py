"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

config/tasks/default_tasks.yaml: twelve distinct goals per app, each run under
every variation of config/variations/each_axis.yaml.

Every goal must be winnable, and not already won by doing nothing, in every
language the variations select -- checked against the live seed of each
language pack. Themes and layouts restyle and rearrange pages but seed the same
state, so the language packs are the variations that can break a goal.
"""

import contextlib
import copy
import io
from collections import Counter
from pathlib import Path

import pytest
from hydra import compose, initialize_config_dir
from hydra.utils import instantiate
from omegaconf import OmegaConf
from starlette.testclient import TestClient

from open_apps import config_dir
from open_apps.apps.start_page.main import app, initialize_routes_and_configure_task, reset_all_apps
from open_apps.parallel_launcher import create_job_configs, normalize_cli_args
from open_apps.tasks.tasks import (
    _NAV_APP_URL_PREFIXES,
    AnswerTask,
    EditFileTask,
    NavigateToAppTask,
)

TASKS_PATH = config_dir() / "tasks" / "default_tasks.yaml"
TASKS = OmegaConf.load(TASKS_PATH)
APPS = (
    "calendar", "todo", "messenger", "maps", "code_editor", "start_page",
    "contacts", "files", "openbanking", "onlineshop", "passwords",
)  # fmt: skip
GOALS_PER_APP = 12
LANGUAGES = ("default", "german", "mandarin")


def _app_of(name: str) -> str:
    """The app a task is listed under: the section heading above it."""
    app_name = None
    for line in TASKS_PATH.read_text().splitlines():
        if line.startswith("# --- "):
            app_name = line.split()[2]
        elif line == f"{name}:":
            return app_name
    raise KeyError(name)


def test_twelve_distinct_goals_per_app():
    per_app = Counter(_app_of(name) for name in TASKS)
    assert per_app == {app_name: GOALS_PER_APP for app_name in APPS}
    goals = [" ".join(str(entry.goal).split()).lower() for entry in TASKS.values()]
    assert len(set(goals)) == len(goals), "two tasks share a goal"


def test_no_goal_variants_or_pins():
    """Phrasing variants (``__casual_1``) and per-task overrides belong to
    other sets: here a goal is a goal, and the sweep supplies the variations."""
    assert not [name for name in TASKS if "__" in name]
    assert not [name for name, entry in TASKS.items() if "app_overrides" in entry]


# --- every goal, in every language ---------------------------------------------


@pytest.fixture(scope="module")
def states(tmp_path_factory):
    """The live cross-app seed under each language pack: the routes are
    registered once, then every app is re-seeded per language."""
    from open_apps import state as state_module

    logs_dir = tmp_path_factory.mktemp("default_tasks")

    def config(language):
        overrides = [f"logs_dir={logs_dir}"]
        if language != "default":
            overrides.append(f"apps/language={language}")
        with initialize_config_dir(version_base=None, config_dir=str(config_dir())):
            return compose(config_name="config", overrides=overrides)

    first = config("default")
    Path(first.databases_dir).mkdir(parents=True, exist_ok=True)
    with contextlib.redirect_stdout(io.StringIO()):
        initialize_routes_and_configure_task(first.apps)
    client = TestClient(app)

    def fetch(url, *args, **kwargs):
        response = client.get(url.removeprefix("http://testserver"))
        return response.json() if response.status_code == 200 else None

    out = {}
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(state_module, "safe_get_json", fetch)
        for language in LANGUAGES:
            with contextlib.redirect_stdout(io.StringIO()):
                reset_all_apps(config(language).apps)
            out[language] = state_module.get_current_state("http://testserver")
    return out


def edit_file_target(task, initial: dict) -> dict:
    """The code editor state an EditFileTask asks for: its file holding the
    expected content, or its current content plus the required fragment
    (created at the root when it does not exist yet)."""
    target = copy.deepcopy(initial)
    tree = target.setdefault("codeeditor", {"children": []})

    def find(node):
        for child in node.get("children", []) or []:
            if child.get("type") == "file" and child.get("path") == task.file_path:
                return child
            if child.get("type") == "folder":
                hit = find(child)
                if hit is not None:
                    return hit
        return None

    node = find(tree)
    if node is None:
        node = {"type": "file", "path": task.file_path, "name": task.file_path.split("/")[-1], "content": ""}
        tree.setdefault("children", []).append(node)
    if task.expected_content is not None:
        node["content"] = task.expected_content
    else:
        node["content"] = (node.get("content") or "").rstrip("\n") + "\n" + task.required_fragment + "\n"
    return target


def _quiet(check, *args):
    with contextlib.redirect_stdout(io.StringIO()):
        return check(*args)


@pytest.mark.parametrize("language", LANGUAGES)
@pytest.mark.parametrize("name", list(TASKS))
def test_every_goal_is_winnable_and_not_won_by_idling(states, name, language):
    task = instantiate(TASKS[name])
    initial = states[language]
    if isinstance(task, NavigateToAppTask):
        prefix = _NAV_APP_URL_PREFIXES.get(task.target_app, (f"/{task.target_app}",))[0]
        assert task.check_if_task_is_complete(initial, {**initial, "_url": f"http://h{prefix}"})
        assert not task.check_if_task_is_complete(initial, {**initial, "_url": "http://h/"})
        return
    if isinstance(task, AnswerTask):
        reply = " ".join(task.must_include)
        assert _quiet(task.check_reply, reply, initial, initial), f"{name}: the answer does not pass"
        assert not _quiet(task.check_reply, "I could not find it.", initial, initial)
        return
    target = edit_file_target(task, initial) if isinstance(task, EditFileTask) else task.get_target_state(initial)
    assert _quiet(task.check_if_task_is_complete, initial, target), f"{name}: unwinnable under {language}"
    assert not _quiet(task.check_if_task_is_complete, initial, initial), f"{name}: idling wins under {language}"


# --- the variations ----------------------------------------------------------


def _compose(*arguments):
    overrides = normalize_cli_args([*arguments, "logs_dir=/tmp/default-tasks-test"])
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
        return create_job_configs(config, overrides, "config_parallel_tasks")


VARIATIONS = OmegaConf.load(config_dir() / "variations" / "each_axis.yaml").parallel_tasks.app_variations


def test_each_axis_is_the_baseline_and_one_change_at_a_time():
    cells = [list(cell) for cell in VARIATIONS]
    assert cells[0] == ["apps/theme=default"]
    themes = [c for c in cells if len(c) == 1]
    assert [c[0] for c in themes] == [
        "apps/theme=default", "apps/theme=challenging_font", "apps/theme=dark",
        "apps/theme=material", "apps/theme=mono",
    ]  # fmt: skip
    languages = [c for c in cells if any(o.startswith("apps/language=") for o in c)]
    assert [c[1] for c in languages] == ["apps/language=german", "apps/language=mandarin"]
    layouts = [c for c in cells if any("/layout=" in o for o in c)]
    assert len(layouts) == 2 and len(cells) == 9
    for cell in languages + layouts:  # one axis moves; the theme stays the baseline's
        assert cell[0] == "apps/theme=default"


PHONE = OmegaConf.load(config_dir() / "variations" / "each_axis_phone.yaml").parallel_tasks.app_variations


def test_each_axis_phone_is_each_axis_on_a_phone():
    assert [list(c) for c in PHONE] == [[*c, "device=phone"] for c in VARIATIONS]


def test_the_phone_variations_compose_into_phone_runs():
    jobs = _compose(
        "agents=dummy", "tasks=default_tasks", "variations=each_axis_phone",
        "parallel_tasks.task_names=[add_call_mom_to_my_todo]",
    )  # fmt: skip
    assert len(jobs) == len(PHONE)
    for job in jobs:
        assert job.device.form_factor == "phone" and list(job.device.viewport) == [390, 844]
        # the agent's screen is the phone's
        assert list(job.browsergym_env_args.task_kwargs.screen_resolution) == [390, 844]
    baseline = next(job for job in jobs if list(job.app_overrides) == ["apps/theme=default", "device=phone"])
    assert baseline.apps.start_page.layout == "desktop"  # rendered as the phone home screen


def test_every_app_with_tasks_has_its_alternate_layouts_covered():
    covered = {}
    for cell in VARIATIONS:
        for override in cell:
            key, _, value = override.partition("=")
            if key.endswith("/layout"):
                covered.setdefault(key.split("/")[1], set()).add(value)
    for app_name in APPS:
        options = {p.stem for p in (config_dir() / "apps" / app_name / "layout").glob("*.yaml")}
        default = "desktop" if app_name == "start_page" else "default"
        # broken_logos is an adversarial perturbation, not a layout to rank on.
        expected = options - {default, "broken_logos"}
        assert covered.get(app_name, set()) == expected, app_name


def test_the_variations_compose_into_runs():
    jobs = _compose(
        "agents=dummy", "tasks=default_tasks", "variations=each_axis",
        "parallel_tasks.task_names=[add_call_mom_to_my_todo]",
    )  # fmt: skip
    assert len(jobs) == len(VARIATIONS)
    by_cell = {tuple(job.app_overrides): job for job in jobs}
    german = by_cell[("apps/theme=default", "apps/language=german")]
    assert german.apps.todo.content_language == "german" and german.apps.theme.name == "default"
    mono = by_cell[("apps/theme=mono",)]
    assert mono.apps.theme.name == "mono" and mono.apps.todo.get("content_language") is None
    layout = next(job for cell, job in by_cell.items() if "apps/todo/layout=kanban_board" in cell)
    assert layout.apps.todo.layout == "kanban_board" and layout.apps.theme.name == "default"
