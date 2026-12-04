"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

config/tasks/default_tasks.yaml: three tasks per app, spread over languages
and layouts by each task's ``app_overrides``, which the parallel launcher
composes into the task's runs.
"""

from collections import Counter, defaultdict

import hydra
import pytest
from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from open_apps import config_dir
from open_apps.parallel_launcher import create_job_configs, normalize_cli_args

TASKS = OmegaConf.load(config_dir() / "tasks" / "default_tasks.yaml")
APPS = (
    "calendar", "todo", "messenger", "maps", "code_editor", "start_page",
    "contacts", "files", "openbanking", "onlineshop", "passwords",
)  # fmt: skip


def _pins(entry) -> tuple[str, dict[str, str]]:
    """(language, {app: layout}) an entry pins."""
    language, layouts = "default", {}
    for override in entry.get("app_overrides") or []:
        key, _, value = override.partition("=")
        if key == "apps/language":
            language = value
        else:
            _, app, group = key.split("/")
            assert group == "layout", override
            layouts[app] = value
    return language, layouts


def _app_of(name: str) -> str:
    """The app a task belongs to: the section heading above it in the file."""
    app = None
    for line in (config_dir() / "tasks" / "default_tasks.yaml").read_text().splitlines():
        if line.startswith("# --- "):
            app = line.split()[2]
        elif line == f"{name}:":
            return app
    raise KeyError(name)


def test_three_tasks_per_app_one_in_each_language():
    by_app = defaultdict(list)
    for name, entry in TASKS.items():
        by_app[_app_of(name)].append(_pins(entry))
    assert sorted(by_app) == sorted(APPS)
    for app, pins in by_app.items():
        assert sorted(language for language, _ in pins) == ["default", "german", "mandarin"], app
        # A layout pin only ever names the task's own app.
        assert all(set(layouts) <= {app} for _, layouts in pins), app
        # Its layouts rotate: an app with three or more uses three different ones.
        used = {layouts.get(app, "default") for _, layouts in pins}
        options = list((config_dir() / "apps" / app / "layout").glob("*.yaml"))
        assert len(used) == min(3, len(options)) or app == "start_page", (app, used)
    languages = Counter(_pins(entry)[0] for entry in TASKS.values())
    assert languages == {"default": 11, "german": 11, "mandarin": 11}


@pytest.mark.parametrize("name", list(TASKS))
def test_every_task_instantiates_with_its_pins(name):
    task = hydra.utils.instantiate(TASKS[name])
    assert list(task.app_overrides or []) == list(TASKS[name].get("app_overrides") or [])


def _compose(*arguments):
    overrides = normalize_cli_args([*arguments, "logs_dir=/tmp/default-tasks-test"])
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
        return create_job_configs(config, overrides, "config_parallel_tasks")


def test_a_theme_sweep_composes_each_tasks_pins_into_its_runs():
    jobs = _compose("agents=dummy", "tasks=default_tasks", "themes=dark")
    assert sorted(job.task_name for job in jobs) == sorted(TASKS)
    for job in jobs:
        pinned = list(TASKS[job.task_name].get("app_overrides") or [])
        assert list(job.app_overrides) == ["apps/theme=dark", *pinned]
        language, layouts = _pins(TASKS[job.task_name])
        assert job.apps.theme.name == "dark"
        expected = None if language == "default" else language
        assert job.apps.todo.get("content_language") == expected, job.task_name
        for app, layout in layouts.items():
            assert job.apps[app].layout == layout, (job.task_name, app)


def test_a_task_pin_composes_without_the_agents_selector():
    (job,) = _compose(
        "agent=dummy", "tasks=default_tasks",
        "parallel_tasks.task_names=[mark_water_plants_as_done]", "themes=mono",
    )  # fmt: skip
    assert list(job.app_overrides) == [
        "apps/theme=mono", "apps/language=german", "apps/todo/layout=grouped_sections",
    ]  # fmt: skip
    assert job.apps.todo.content_language == "german"
    assert job.apps.todo.layout == "grouped_sections"
