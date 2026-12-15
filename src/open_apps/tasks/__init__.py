"""Public OpenApps task API.

Exposes:
  - ``Task`` and concrete task subclasses (re-exported from
    :mod:`open_apps.tasks.tasks`).
  - :func:`load_task` / :func:`list_task_keys` / :func:`list_task_groups`
    to instantiate or enumerate the tasks declared in ``config/tasks/``.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path

from hydra.utils import instantiate
from omegaconf import DictConfig, OmegaConf

from open_apps import config_dir
from open_apps.task_apps import config_app, task_apps
from open_apps.tasks.tasks import (
    AbstentionTask,
    AddEventTask,
    AmbiguityTask,
    AddToDoTask,
    CompositeTask,
    DeleteToDoTask,
    EditFileTask,
    MarkToDoDoneTask,
    NavigateToAppTask,
    RemoveEventTask,
    RemoveLandmarkTask,
    SavePlaceTask,
    SendMessageTask,
    Task,
)

__all__ = [
    "AbstentionTask",
    "AddEventTask",
    "AmbiguityTask",
    "AddToDoTask",
    "CompositeTask",
    "DeleteToDoTask",
    "EditFileTask",
    "MarkToDoDoneTask",
    "NavigateToAppTask",
    "RemoveEventTask",
    "RemoveLandmarkTask",
    "SavePlaceTask",
    "SendMessageTask",
    "Task",
    "list_task_groups",
    "list_task_keys",
    "load_task",
    "task_config",
]


def _tasks_dir() -> Path:
    return config_dir() / "tasks"


def list_task_groups() -> list[str]:
    """The task sets in ``config/tasks/``: the options of Hydra's ``tasks`` group.

    ``all_tasks`` is the paper's inventory (``original_tasks`` +
    ``user_goal_variations``); every other set has its own file and is
    combined with it on the command line (``tasks=[all_tasks,openbanking]``).
    """
    return sorted(p.stem for p in _tasks_dir().glob("*.yaml"))


@cache
def _load_group(name: str) -> DictConfig:
    """One task set as a flat ``{task_key: config}`` map.

    ``all_tasks.yaml`` uses a Hydra-style ``defaults`` list to compose
    sibling files. Plain ``OmegaConf.load`` does not resolve that list, so
    Hydra's merge is replicated here; a flat file is loaded as-is. Cached:
    every ``list_tasks`` call would otherwise re-parse ~550 tasks, and the
    files do not change under a running process.
    """
    path = _tasks_dir() / f"{name}.yaml"
    if not path.is_file():
        raise ValueError(
            f"Unknown task group {name!r}. Available: {list_task_groups()}"
        )
    cfg = OmegaConf.load(path) or OmegaConf.create({})
    includes = cfg.pop("defaults", None)
    if includes is None:
        return cfg
    merged = OmegaConf.create({})
    for include in includes:
        if include == "_self_":
            merged = OmegaConf.merge(merged, cfg)
        else:
            merged = OmegaConf.merge(merged, _load_group(include))
    return merged


def _load_tasks_cfg(group: str | None = None) -> DictConfig:
    """The tasks of one set, or of every set when ``group`` is None.

    Keys are unique across the files (``tests/test_task_registry.py``
    checks), so the union loses nothing: ``all_tasks`` only repeats its
    includes.
    """
    if group is not None:
        return _load_group(group)
    merged: dict = {}
    for name in list_task_groups():
        merged.update(_load_group(name).items())
    return OmegaConf.create(merged)


def _starts_in(task_cfg, app: str) -> bool:
    """Whether a task can be run from a session serving ``app``.

    The apps the task touches (:func:`open_apps.task_apps.task_apps`); for a
    navigation task only the one it starts in, since a session landing on
    its target would score it complete before the first action. ``app`` may
    be an MCP/URL key (``messages``) or a ``config/apps`` name (``messenger``).
    """
    return config_app(app) in task_apps(task_cfg, navigation="source")


def list_task_keys(app: str | None = None, group: str | None = None) -> list[str]:
    """List task keys, optionally filtered by app and by task set.

    Args:
        app: If given, only tasks that touch this app (a navigation task:
            that start in it). A task that touches several apps is listed
            under each. An ``AnswerTask`` touches none: it is only listed
            unfiltered, or by its ``group``.
        group: If given, only this task set (see :func:`list_task_groups`);
            otherwise every set.
    """
    cfg = _load_tasks_cfg(group)
    return [k for k, v in cfg.items() if app is None or _starts_in(v, app)]


def load_task(key: str, app: str | None = None, group: str | None = None) -> Task:
    """Hydra-instantiate the task identified by ``key``.

    Args:
        key: Task key, from any set under ``config/tasks/``.
        app: If given, validates the task touches (a navigation task: starts
            in) this app and raises ``ValueError`` otherwise.
        group: If given, look the key up in this set only.
    """
    return instantiate(task_config(key, app=app, group=group))


def task_config(key: str, app: str | None = None, group: str | None = None) -> DictConfig:
    """The config :func:`load_task` instantiates, validated the same way.

    For checks that read the config rather than the task, like
    :func:`open_apps.apps.availability.task_needs_onlineshop`.
    """
    cfg = _load_tasks_cfg(group)
    if key not in cfg:
        where = f"task group {group!r}" if group else "config/tasks/"
        raise ValueError(
            f"Unknown task key {key!r} in {where}. "
            f"List them with list_task_keys(group=...); groups: {list_task_groups()}"
        )
    task_cfg = cfg[key]
    if app is not None and not _starts_in(task_cfg, app):
        cls = str(task_cfg.get("_target_", "")).rsplit(".", 1)[-1]
        touched = task_apps(task_cfg, navigation="source")
        raise ValueError(
            f"Task {key!r} ({cls}) runs in {touched or 'no app'}, not {app!r}"
        )
    return task_cfg
