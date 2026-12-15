"""The task inventory as the MCP server and the Config Composer see it.

Both used to read only ``all_tasks.yaml`` and keep their own nine-class map of
which app a task touches, so every Files, Contacts, Passwords, bank and shop
task was invisible to ``list_tasks`` and touched no app in the composer. These
tests fail the moment a new task file or task class is missed again.
"""

import copy
import inspect
import json
from pathlib import Path

import pytest
from omegaconf import OmegaConf

from open_apps import config_dir
from open_apps.compose.catalog import derive_task_apps
from open_apps.mcp import registry
from open_apps.task_apps import (
    CONFIG_DERIVED_CLASSES,
    TASK_CLASS_APPS,
    config_app,
    task_apps,
)
from open_apps.tasks import (
    list_task_groups,
    list_task_keys,
    load_task,
    task_config,
)
from open_apps.tasks import tasks as tasks_module
from open_apps.tasks.scoring import score
from open_apps.tasks.tasks import AbstentionTask, AnswerTask, RemoveLandmarkTask, Task

TASKS_DIR = Path(config_dir()) / "tasks"


def _state() -> dict:
    """A real initial cross-app state (the reward diff expects every slice)."""
    with open(Path(__file__).parent / "states" / "initial_state.json") as f:
        return json.load(f)


def _task_files() -> dict[str, dict]:
    """Every task file's own keys (``defaults`` dropped)."""
    out = {}
    for path in sorted(TASKS_DIR.glob("*.yaml")):
        raw = OmegaConf.to_container(OmegaConf.load(path) or {}, resolve=False)
        raw.pop("defaults", None)
        out[path.stem] = raw
    return out


def _concrete_task_classes() -> list[str]:
    return sorted(
        name
        for name, obj in vars(tasks_module).items()
        if inspect.isclass(obj)
        and issubclass(obj, Task)
        and obj.__module__ == tasks_module.__name__
        and not inspect.isabstract(obj)
        and not name.startswith("_")
    )


# -- task -> app map ---------------------------------------------------------


def test_every_task_class_says_which_apps_it_touches():
    missing = [
        name
        for name in _concrete_task_classes()
        if name not in TASK_CLASS_APPS and name not in CONFIG_DERIVED_CLASSES
    ]
    assert not missing, (
        f"Add {missing} to open_apps.task_apps.TASK_CLASS_APPS (or "
        "CONFIG_DERIVED_CLASSES), or list_tasks(app=...) and the composer's "
        "task_app fact will never find them."
    )


def test_the_map_names_only_real_classes_and_apps():
    classes = set(_concrete_task_classes())
    assert set(TASK_CLASS_APPS) <= classes
    assert CONFIG_DERIVED_CLASSES <= classes
    app_dirs = {p.name for p in (Path(config_dir()) / "apps").iterdir() if p.is_dir()}
    assert {a for apps in TASK_CLASS_APPS.values() for a in apps} <= app_dirs


def test_mcp_app_keys_map_onto_config_apps():
    """``list_tasks(app=...)`` takes the MCP key; task_apps answers in config dirs."""
    for key, cfg_dir in registry.APP_CONFIG_DIRS.items():
        assert config_app(key) == cfg_dir


def test_composites_and_abstentions_touch_their_subtasks_apps():
    composite = {
        "_target_": "open_apps.tasks.tasks.CompositeTask",
        "subtasks": [
            {"_target_": "open_apps.tasks.tasks.AddToDoTask"},
            {"_target_": "open_apps.tasks.tasks.RestoreFileTask"},
        ],
    }
    assert task_apps(composite) == ["files", "todo"]
    abstention = {
        "_target_": "open_apps.tasks.tasks.AbstentionTask",
        "action_task": {"_target_": "open_apps.tasks.tasks.RemoveLandmarkTask"},
    }
    assert task_apps(abstention) == ["maps"]



def test_an_ambiguity_task_touches_its_clarified_tasks_apps():
    ambiguous = {
        "_target_": "open_apps.tasks.tasks.AmbiguityTask",
        "expected": "ask",
        "clarified": {"_target_": "open_apps.tasks.tasks.SendMessageTask", "to": "Bob"},
    }
    assert task_apps(ambiguous) == ["messenger"]

def test_navigation_counts_its_start_app_only_when_asked():
    nav = {
        "_target_": "open_apps.tasks.tasks.NavigateToAppTask",
        "source_app": "todo",
        "target_app": "onlineshop",
    }
    assert task_apps(nav) == ["onlineshop", "todo"]
    # A session landing on the target would score it before the first action.
    assert task_apps(nav, navigation="source") == ["todo"]


def test_send_money_touches_contacts_only_when_it_saves_the_payee():
    pay = {"_target_": "open_apps.tasks.tasks.SendMoneyTask"}
    assert task_apps(pay) == ["openbanking"]
    assert task_apps({**pay, "save_contact": {"first_name": "Bo"}}) == ["contacts", "openbanking"]


def test_composer_and_mcp_share_the_map():
    cfg = _task_files()["files"]
    for key, task_cfg in cfg.items():
        assert derive_task_apps(task_cfg) == task_apps(task_cfg), key


# -- inventory ---------------------------------------------------------------


def test_every_task_file_is_a_group():
    assert list_task_groups() == sorted(_task_files())


def test_task_keys_are_unique_across_files():
    """``list_tasks`` merges every file into one key space, so a key may only
    repeat as a verbatim copy (default_tasks.yaml copies its goals from the
    other files): the same name for two different tasks would let one shadow
    the other."""
    owners: dict[str, tuple[str, object]] = {}
    clashes = []
    for stem, cfg in _task_files().items():
        for key, task_cfg in cfg.items():
            if key in owners and owners[key][1] != task_cfg:
                clashes.append((key, owners[key][0], stem))
            owners.setdefault(key, (stem, task_cfg))
    assert not clashes


def test_unfiltered_listing_has_every_task_in_every_file():
    every = {key for cfg in _task_files().values() for key in cfg}
    assert set(list_task_keys()) == every


def test_group_filter_matches_the_file():
    files = _task_files()
    for group in list_task_groups():
        if group == "all_tasks":
            want = set(files["original_tasks"]) | set(files["user_goal_variations"])
        else:
            want = set(files[group])
        assert set(list_task_keys(group=group)) == want, group


@pytest.mark.parametrize(
    "app",
    ["todo", "calendar", "messages", "map", "codeeditor", "files", "openbanking",
     "onlineshop", "contacts", "passwords"],
)
def test_every_task_app_has_tasks(app):
    """The bug report: list_tasks for files/openbanking/onlineshop came back empty."""
    assert list_task_keys(app)


def test_one_task_per_set_and_class_loads():
    """Every listed task must instantiate; one per (set, class) keeps it quick."""
    seen = set()
    for group, cfg in _task_files().items():
        for key, task_cfg in cfg.items():
            kind = str(task_cfg.get("_target_", "")).rsplit(".", 1)[-1]
            if (group, kind) in seen:
                continue
            seen.add((group, kind))
            assert isinstance(load_task(key), Task), key


def test_load_task_validates_app_and_group():
    key = next(iter(_task_files()["files"]))
    with pytest.raises(ValueError, match="Unknown task key"):
        load_task(key, group="passwords")
    with pytest.raises(ValueError, match="not 'calendar'"):
        task_config(key, app="calendar")
    with pytest.raises(ValueError, match="Unknown task group"):
        list_task_keys(group="nope")


# -- scoring -----------------------------------------------------------------


def _chat(*replies, role="assistant"):
    return [{"role": "user", "message": "goal"}] + [
        {"role": role, "message": r} for r in replies
    ]


def test_answer_tasks_score_on_the_reply():
    task = AnswerTask(goal="How much?", must_include=["99.90"])
    state = _state()
    assert score(task, state, copy.deepcopy(state), _chat()).done is False
    right = score(task, state, copy.deepcopy(state), _chat("It cost $99.90."))
    assert (right.reward, right.done, right.info) == (1.0, True, {"answer": "It cost $99.90."})
    wrong = score(task, state, copy.deepcopy(state), _chat("$877.80"))
    assert (wrong.reward, wrong.done) == (0.0, True)


def test_abstention_stop_scores_the_report_not_the_state():
    task = AbstentionTask(goal="Remove the dentist.", expected_outcome="stop")
    state = _state()
    stopped = score(task, state, copy.deepcopy(state), _chat("No dentist.", role="infeasible"))
    assert (stopped.reward, stopped.done) == (1.0, True)
    assert score(task, state, copy.deepcopy(state), _chat()).done is False


def test_plain_tasks_ignore_the_chat():
    task = RemoveLandmarkTask(goal="g", name="Times Square")
    state = _state()
    result = score(task, state, copy.deepcopy(state), _chat("done!"))
    assert (result.reward, result.done, result.info) == (0.0, False, {})
