"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""
"""Which apps a task touches, read off its config.

The one place that knows it. The Config Composer's ``task_app`` rule fact and
the MCP server's ``list_tasks(app=...)`` both ask here; each used to keep its
own class map, and both stopped at the nine classes of the paper's apps, so
every Files, Contacts, Passwords, bank and shop task touched no app at all.
``tests/test_task_registry.py`` fails when a new task class is added without an
entry, which is how the copies went stale.

Reads the config only, by class *name*, and lives outside :mod:`open_apps.tasks`
on purpose: importing that package loads the reward engine (DeepDiff, pandas,
numpy), which the composer's catalog build should not pay for to answer this.

App names are ``config/apps`` group names (``messenger``, ``maps``,
``code_editor``). :data:`APP_KEY_TO_CONFIG_APP` maps the URL-stem keys the MCP
server, ``NavigateToAppTask`` and the start page use (``messages``, ``map``,
``codeeditor``) onto them.
"""

from typing import Any

from omegaconf import OmegaConf

from open_apps.apps.availability import task_needs_onlineshop

#: The apps whose state each task class writes. Classes whose apps depend on
#: the instance (:data:`CONFIG_DERIVED_CLASSES`) are not listed.
TASK_CLASS_APPS: dict[str, tuple[str, ...]] = {
    "AddEventTask": ("calendar",),
    "RemoveEventTask": ("calendar",),
    "AddToDoTask": ("todo",),
    "MarkToDoDoneTask": ("todo",),
    "DeleteToDoTask": ("todo",),
    "SendMessageTask": ("messenger",),
    "SavePlaceTask": ("maps",),
    "RemoveLandmarkTask": ("maps",),
    "EditFileTask": ("code_editor",),
    "AddContactTask": ("contacts",),
    "EditContactTask": ("contacts",),
    "DeleteContactTask": ("contacts",),
    "AddPasswordTask": ("passwords",),
    "EditPasswordTask": ("passwords",),
    "DeletePasswordTask": ("passwords",),
    "DeleteFileTask": ("files",),
    "RestoreFileTask": ("files",),
    "PermanentlyDeleteTask": ("files",),
    "RenameFileTask": ("files",),
    "MoveFileTask": ("files",),
    # Downloaded from the bank, scored where it lands.
    "DownloadStatementTask": ("openbanking", "files"),
    # Checkout charges the bank card and writes a receipt into Files.
    "BuyWithCardTask": ("onlineshop", "openbanking", "files"),
    "DeclinedCardPurchaseTask": ("onlineshop", "openbanking"),
    # Plus contacts with ``save_contact`` (see task_apps).
    "SendMoneyTask": ("openbanking",),
}

#: Task classes whose apps come from the instance, not the class:
#: ``NavigateToAppTask`` names its apps, ``CompositeTask``,
#: ``AbstentionTask`` and ``AmbiguityTask`` wrap other tasks, and
#: ``AnswerTask`` only *reads* (it is scored on the agent's reply), so it
#: touches nothing.
CONFIG_DERIVED_CLASSES = frozenset(
    {"NavigateToAppTask", "CompositeTask", "AbstentionTask", "AmbiguityTask", "AnswerTask"}
)

#: URL-stem app keys that differ from their ``config/apps`` group name.
APP_KEY_TO_CONFIG_APP = {
    "map": "maps",
    "messages": "messenger",
    "codeeditor": "code_editor",
    "uilibrary": "ui_library",
}

# Every task starts on the start page, so "touches start_page" carries no
# information and would match every task.
_NOT_A_TASK_APP = {"start_page"}


def config_app(app: str) -> str:
    """The ``config/apps`` group name for an app key (identity when they agree)."""
    return APP_KEY_TO_CONFIG_APP.get(app, app)


def task_apps(task_cfg: Any, *, navigation: str = "both") -> list[str]:
    """The ``config/apps`` apps a task touches, sorted.

    Each class writes the apps :data:`TASK_CLASS_APPS` gives it;
    ``CompositeTask`` touches the union of its sub-tasks, ``AbstentionTask``
    its ``action_task``'s (none for a clarify/stop task without one) and
    ``AmbiguityTask`` its ``clarified`` task's (what the user means once asked). On top of
    that, ``onlineshop`` is added exactly when
    :func:`open_apps.apps.availability.task_needs_onlineshop` says so, so this
    agrees with the launcher's refusal of a shop task the run does not serve.

    ``navigation`` picks a ``NavigateToAppTask``'s apps: ``both`` (the
    composer: the task needs both apps served) or ``source`` (only the app it
    starts in: an MCP session serving the target app would score the task
    complete on reset).

    Known blind spot: an app a task only *reads* (the OpenBanking tasks look a
    figure up in the bank, then write it to todo/calendar/messenger) is not
    derived, because nothing in the task config says so structurally.
    """
    raw = (
        OmegaConf.to_container(task_cfg, resolve=False)
        if OmegaConf.is_config(task_cfg)
        else task_cfg
    )
    apps: set[str] = set()

    def visit(node: Any) -> None:
        if not isinstance(node, dict):
            return
        kind = str(node.get("_target_", "")).rsplit(".", 1)[-1]
        apps.update(TASK_CLASS_APPS.get(kind, ()))
        if kind == "NavigateToAppTask":
            keys = ("source_app",) if navigation == "source" else ("source_app", "target_app")
            apps.update(config_app(node[k]) for k in keys if node.get(k))
        if kind == "SendMoneyTask" and node.get("save_contact"):
            apps.add("contacts")
        for sub in node.get("subtasks") or []:
            visit(sub)
        visit(node.get("action_task"))
        visit(node.get("clarified"))

    visit(raw)
    # The shop check is textual, so it would also catch a navigation task's
    # ``target_app: onlineshop``, which ``source`` deliberately leaves out.
    starts_elsewhere = (
        navigation == "source"
        and isinstance(raw, dict)
        and str(raw.get("_target_", "")).endswith(".NavigateToAppTask")
    )
    if task_needs_onlineshop(raw) and not starts_elsewhere:
        apps.add("onlineshop")
    return sorted(apps - _NOT_A_TASK_APP)
