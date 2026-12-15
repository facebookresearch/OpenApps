"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The JSON document the page's ``<openapps-leaderboard>`` element renders.

One tab (the directories searched), one row per model ranked by success, and
per row the model page: totals, how its runs were configured and how to
reproduce them, success broken down by app and layout, theme and device, and
every episode. Everything comes from :class:`~.runs.Results`; the element only
sorts and formats.
"""

from __future__ import annotations

import datetime as dt
import shlex
import random
import statistics
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

from open_apps.results_preview import reproduce
from open_apps.results_preview.runs import ModelRow, Results, Run, read_trace

#: The app a task is in, from its class (config/tasks: ``_target_``).
_APP_BY_CLASS = {
    "AddEventTask": "calendar",
    "RemoveEventTask": "calendar",
    "AddToDoTask": "todo",
    "DeleteToDoTask": "todo",
    "MarkToDoDoneTask": "todo",
    "SendMessageTask": "messenger",
    "SavePlaceTask": "maps",
    "RemoveLandmarkTask": "maps",
    "EditFileTask": "code_editor",
    "MoveFileTask": "files",
    "RenameFileTask": "files",
    "DeleteFileTask": "files",
    "RestoreFileTask": "files",
    "PermanentlyDeleteTask": "files",
    "AddContactTask": "contacts",
    "EditContactTask": "contacts",
    "DeleteContactTask": "contacts",
    "SendMoneyTask": "openbanking",
    "DownloadStatementTask": "openbanking",
    "BuyWithCardTask": "onlineshop",
    "DeclinedCardPurchaseTask": "onlineshop",
    "NavigateToAppTask": "multi-app",
}
#: Shown above the Reproduce commands; more are counted, not listed.
SHOW_COMMANDS = 8
#: Runs per app whose action log the page carries. A sample, not every run:
#: a sweep's logs are thousands of steps, and a few per app show how an agent
#: goes about each one.
SAMPLE_PER_APP = 3


def app_of(run: Run) -> str:
    name = (run.task_class or "").rsplit(".", 1)[-1]
    return _APP_BY_CLASS.get(name, "other")


def theme_of(run: Run) -> str:
    for override in run.overrides:
        key, _, value = override.partition("=")
        if key == "apps/theme" and value:
            return value
    return "default"


def layout_of(run: Run) -> str:
    """The layout of the run's app (``apps/<app>/layout=``); a multi-app task
    names every layout it was given."""
    layouts = {}
    for override in run.overrides:
        key, _, value = override.partition("=")
        bits = key.split("/")
        if len(bits) == 3 and bits[0] == "apps" and bits[2] == "layout" and value:
            layouts[bits[1]] = value
    app = app_of(run)
    if app in layouts:
        return layouts[app]
    if app == "multi-app" and layouts:
        return " + ".join(sorted(set(layouts.values())))
    return "default"


def content_of(run: Run) -> str:
    """The run's content pack (``apps/<app>/content=``: a language, misleading
    or adversarial text) and adversarial pop-ups, else "default"."""
    contents, extra = {}, []
    for override in run.overrides:
        key, _, value = override.partition("=")
        bits = key.split("/")
        if len(bits) == 3 and bits[0] == "apps" and bits[2] == "content" and value:
            contents[bits[1]] = value
        elif key == "apps/pop_ups" and value:
            extra.append(f"pop-ups {value}")
    app = app_of(run)
    found = contents.get(app) or (sorted(set(contents.values()))[0] if contents else None)
    parts = ([found] if found else []) + extra
    return ", ".join(parts) or "default"


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _mean(values: Sequence[float]) -> Optional[float]:
    return sum(values) / len(values) if values else None


def _counted(runs: Sequence[Run]) -> list[Run]:
    return [r for r in runs if not r.errored]


def _steps(runs: Sequence[Run], success: bool) -> list[int]:
    """Steps of the episodes that passed (or failed). Kept apart: a pooled mean
    moves with the success rate (passed episodes stop early, failed ones run
    toward max_steps)."""
    return [r.n_steps for r in runs if r.success == success and r.n_steps is not None]


def _slice(value: str, runs: Sequence[Run], **extra: Any) -> dict:
    counted = _counted(runs)
    successes = sum(r.success for r in counted)
    return {
        "value": value,
        "episodes": len(counted),
        "tasks": len({r.task for r in counted}),
        "success_rate": successes / len(counted) if counted else None,
        "mistakes": len(counted) - successes,
        "errored": len(runs) - len(counted),
        "steps_mean_success": _mean(_steps(counted, True)),
        "steps_mean_failure": _mean(_steps(counted, False)),
        **extra,
    }


def _grouped(runs: Sequence[Run], key: Callable[[Run], Any]) -> dict[Any, list[Run]]:
    groups: dict[Any, list[Run]] = defaultdict(list)
    for run in runs:
        groups[key(run)].append(run)
    return groups


def _by_default_first(value: str) -> tuple:
    return (value != "default", value)


def breakdowns(runs: Sequence[Run]) -> dict[str, list[dict]]:
    by_app = _grouped(runs, app_of)
    layouts = _grouped(runs, lambda r: (app_of(r), layout_of(r)))
    devices = _grouped(runs, lambda r: (r.device, r.viewport))
    return {
        "app": [_slice(app, by_app[app]) for app in sorted(by_app)],
        "layout": [
            _slice(layout, layouts[(app, layout)], app=app)
            for app, layout in sorted(layouts, key=lambda k: (k[0], *_by_default_first(k[1])))
        ],
        "theme": [
            _slice(theme, group)
            for theme, group in sorted(
                _grouped(runs, theme_of).items(), key=lambda kv: _by_default_first(kv[0])
            )
        ],
        "device": [
            _slice(name, devices[(name, viewport)], viewport=list(viewport) if viewport else None)
            for name, viewport in sorted(devices, key=lambda k: (k[0] != "desktop", k[0]))
        ],
    }


def totals(row: ModelRow) -> dict:
    counted = _counted(row.runs)
    steps = [r.n_steps for r in counted if r.n_steps is not None]
    return {
        # Episodes are scored runs (a task once per variation and seed);
        # tasks are the distinct tasks among them.
        "episodes": len(counted),
        "tasks": row.tasks,
        "apps": len({app_of(r) for r in counted} - {"other"}) or None,
        "scored": len(counted),
        "successes": row.successes,
        "mistakes": len(counted) - row.successes,
        "errored": row.errored,
        "steps": sum(steps) if steps else None,
        "steps_mean": _mean(steps),
        "steps_median": float(statistics.median(steps)) if steps else None,
        "steps_mean_success": row.mean_passed_steps,
        "steps_mean_failure": row.mean_failed_steps,
        # Input + output, over the episodes whose agent reported usage.
        "tokens": sum(row.tokens) if row.tokens else None,
        "tokens_mean": row.mean_tokens,
        "tokens_reported": len(row.tokens),
    }


def _commands(row: ModelRow) -> tuple[list[dict], list[str]]:
    """The Reproduce commands (one per configuration and tasks-variations
    grid) and the notes that explain them."""
    rep = reproduce.commands(row.runs)
    notes = []
    if rep.n_configs > 1:
        why = f" (they differ in {', '.join(rep.differs_in)})" if rep.differs_in else ""
        notes.append(f"These runs came from {rep.n_configs} configurations{why}: one command each.")
    if len(rep.commands) > rep.n_configs:
        notes.append(
            "They do not form one tasks × variations grid, so the tasks that ran "
            "the same variations share a command."
        )
    guessed = sorted({c.agent for c in rep.commands if c.agent_guessed and c.agent})
    if guessed:
        notes.append(
            "The runs' configs do not record the agent config; "
            f"{', '.join(guessed)} is the one in config/agent/ with this model's name."
        )
    if any(c.agent_unknown for c in rep.commands):
        notes.append(
            "The runs' configs do not record the agent config: replace "
            f"{reproduce.UNKNOWN_AGENT} with its name."
        )
    if any(r.setup and r.setup.hostname for r in row.runs):
        notes.append("They used a self-hosted model server: add agent.hostname=<yours>.")
    if rep.cluster == "slurm":
        notes.append(
            "They ran on SLURM: add mode=slurm_cluster, a logs_dir and your "
            "slurm_sweep_launcher settings to launch there."
        )
    commands = []
    for command in rep.commands[:SHOW_COMMANDS]:
        label = (
            f"{_plural(command.n_runs, 'run')}: {_plural(len(command.tasks), 'task')} × "
            f"{_plural(len(command.variations), 'variation')}"
        )
        if rep.n_configs > 1:
            label = f"Configuration {command.config + 1} · {label}"
        commands.append({"label": label, "text": command.text})
    more = len(rep.commands) - SHOW_COMMANDS
    if more > 0:
        notes.append(f"… and {more} more commands.")
    return commands, notes


def _episode(i: int, run: Run) -> dict:
    return {
        "id": i,
        "task": run.task,
        "goal": run.goal,
        "app": app_of(run),
        "layout": layout_of(run),
        "theme": theme_of(run),
        "content": content_of(run),
        "device": run.device,
        "variation": run.variation,
        # Errored runs are not scored: neither a success nor a mistake.
        "success": None if run.errored else run.success,
        "termination": run.ending,
        "steps": run.n_steps,
        "tokens": run.tokens,
        "error": run.error,
        "seed": run.seed,
        "dir": run.exp_dir,
    }


def details(row: ModelRow) -> dict:
    commands, notes = _commands(row)
    runs = sorted(row.runs, key=lambda r: (r.task, r.variation, r.seed))
    commits = {r.setup.commit for r in row.runs if r.setup is not None and r.setup.commit}
    return {
        "totals": totals(row),
        "breakdowns": breakdowns(row.runs),
        "config": [
            {"name": title, "items": [[label, value] for label, value in items]}
            for title, items in reproduce.configuration(row.runs)
        ],
        "commands": commands,
        "command_notes": notes,
        "git_commit": next(iter(commits)) if len(commits) == 1 else None,
        "episodes": _with_traces([_episode(i, run) for i, run in enumerate(runs)], runs, row.label),
    }


def _with_traces(episodes: list[dict], runs: Sequence[Run], label: str) -> list[dict]:
    """Attach the action log of up to ``SAMPLE_PER_APP`` runs of each app.
    The draw is seeded by the model's name, so a rebuild picks the same runs
    and the page is reproducible; runs with no readable log are skipped and
    the next drawn takes their place."""
    by_app: dict[str, list[int]] = defaultdict(list)
    for i, episode in enumerate(episodes):
        if runs[i].exp_dir:
            by_app[episode["app"]].append(i)
    rng = random.Random(f"action-logs:{label}")
    for app in sorted(by_app):
        picked = 0
        for i in rng.sample(by_app[app], len(by_app[app])):
            if picked == SAMPLE_PER_APP:
                break
            trace = read_trace(Path(runs[i].exp_dir))
            if trace:
                episodes[i]["trace"] = trace["steps"]
                episodes[i]["final_action"] = trace["final_action"]
                picked += 1
    return episodes


def _date(epoch: Optional[float]) -> Optional[str]:
    if epoch is None:
        return None
    return dt.datetime.fromtimestamp(epoch, tz=dt.timezone.utc).strftime("%Y-%m-%d")


def aliases(row: ModelRow) -> list[str]:
    """The agent configs behind a row's runs (``agent=`` in a sweep), when
    they differ from its display name: a TBA entry under either name is the
    same model."""
    names = {r.setup.agent_config for r in row.runs if r.setup is not None and r.setup.agent_config}
    return sorted(n for n in names if n != row.label)


def model_row(row: ModelRow) -> dict:
    lo, hi = row.ci or (None, None)
    return {
        "id": row.label,
        "agent": row.label,
        "aliases": aliases(row),
        "org": None,
        "model": None,
        "rank": row.rank,
        "date": _date(row.latest),
        "logs": row.sources,
        "duplicates_dropped": row.replaced,
        "errored": row.errored,
        "success": {"rate": row.rate, "ci_low": lo, "ci_high": hi, "n": row.episodes},
        "steps": {"rate": row.mean_steps},
        "details": details(row),
    }


def sweep_commands(runs: Sequence[Run]) -> list[dict]:
    """The sweeps behind the runs, as typed (each job records its
    ``sweep_command``), oldest first, each labelled with the models it ran."""
    sweeps: dict[str, list[Run]] = {}
    for run in sorted(runs, key=lambda r: r.started):
        if run.sweep_command:
            # Shared pages go round: keys, nodes, paths and queues stay off them.
            sweeps.setdefault(reproduce.public_command(run.sweep_command), []).append(run)
    return [
        {
            "text": text,
            "label": f"{_plural(len(swept), 'run')} · "
            + ", ".join(sorted({r.agent for r in swept})),
        }
        for text, swept in sweeps.items()
    ]


def swept_agents(command: str) -> list[str]:
    """The agent configs a sweep command names (``agents=a,b`` or ``agent=a``)."""
    try:
        words = shlex.split(command)
    except ValueError:
        return []
    names = []
    for word in words:
        key, sep, value = word.partition("=")
        if sep and key in ("agents", "agent"):
            names += [n.strip() for n in value.split(",") if n.strip()]
    return names


def tba(results: Results, extra: Sequence[str] = ()) -> list[dict]:
    """Models with a row coming but no finished runs yet, shown faded under the
    ranked ones: the ``extra`` names (``--tba``), then the agents a recorded
    sweep names that have no row. A name matches a row by its display name or
    agent config, ignoring case."""
    known = set()
    for row in results.rows:
        known.add(row.label.lower())
        known.update(a.lower() for a in aliases(row))
    entries, seen = [], set()

    def add(name: str, source: str) -> None:
        key = name.lower()
        if key not in known and key not in seen:
            seen.add(key)
            entries.append({"name": name, "source": source})

    for name in extra:
        add(name, "added")
    for command in sweep_commands(results.runs):
        for name in swept_agents(command["text"]):
            add(name, "sweep")
    return entries


def tab_name(paths: Sequence[str]) -> str:
    names = [Path(p).resolve().name or str(p) for p in paths]
    return " + ".join(names) if names else "runs"


def document(results: Results, tba_names: Sequence[str] = ()) -> dict:
    name = tab_name(results.paths)
    return {
        "title": "OpenApps Leaderboard · local preview",
        "generated_at": results.generated,
        "local": True,
        # The token column starts hidden when no run reported usage.
        "tokens": any(r.tokens is not None for r in results.runs),
        "paths": results.paths,
        "unfinished": len(results.unfinished),
        "skipped": len(results.skipped),
        "suites": {
            name: {
                "suite": name,
                "episodes": results.n_episodes,
                "tasks": len({r.task for r in results.runs if not r.errored}),
                "rows": [model_row(r) for r in results.rows],
                "commands": sweep_commands(results.runs),
                "tba": tba(results, tba_names),
            }
        },
    }
