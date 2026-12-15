"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

``uv run -m open_apps.results_preview [DIR ...]`` and the post-sweep hook.
"""

from __future__ import annotations

import argparse
import shlex
import socket
import sys
from pathlib import Path
from typing import Optional, Sequence

from open_apps.results_preview.page import DEFAULT_PORT, Page, plural, serve
from open_apps.results_preview.progress import Status
from open_apps.results_preview.runs import Results, collect

DEFAULT_LOGS = Path("log_outputs")
MODULE = "open_apps.results_preview"
#: Copies only what the preview reads from a cluster's logs to a laptop
#: (Hydra's overrides.yaml only exists if the run saved one; episode.json and
#: experiment.log carry the sampled action logs).
#: (W&B's own config.yaml copies and the app databases are left behind.)
RSYNC = (
    "rsync -am --exclude='wandb/' --exclude='databases/' --include='*/' "
    "--include='summary_info.json' --include='config.yaml' --include='overrides.yaml' "
    "--include='episode.json' --include='experiment.log' "
    "--exclude='*' "
    "<cluster>:<logs>/ ./runs/"
)
_SHOW_SKIPPED = 5


def command(paths: Sequence[str | Path]) -> str:
    return f"uv run -m {MODULE} " + " ".join(shlex.quote(str(p)) for p in paths)


def _num(value: Optional[float]) -> str:
    return "-" if value is None else f"{value:.1f}"


def summary(results: Results) -> str:
    """The table as terminal lines."""
    width = max([len(r.label) for r in results.rows] + [12])
    lines = []
    for r in results.rows:
        if r.rate is None:
            rate = "    -  (no counted episodes)"
        else:
            lo, hi = r.ci
            rate = f"{r.rate * 100:5.1f}% [{lo * 100:.1f}-{hi * 100:.1f}]"
        tokens = "" if r.mean_tokens is None else f", {r.mean_tokens:,.0f} tokens"
        lines.append(
            f"{r.rank:>3}. {r.label:<{width}}  success {rate:<19}  "
            f"{plural(r.episodes, 'episode')}, {plural(r.tasks, 'task')}, "
            f"{r.errored} errored, steps {_num(r.mean_passed_steps)} passed / "
            f"{_num(r.mean_failed_steps)} failed{tokens}"
        )
    extra = []
    if results.n_errored:
        extra.append(f"{results.n_errored} errored runs not counted")
    if results.duplicates:
        extra.append(f"{results.duplicates} re-runs replaced")
    if results.unfinished:
        extra.append(f"{len(results.unfinished)} unfinished")
    if results.skipped:
        extra.append(f"{len(results.skipped)} skipped")
    n = len(results.rows)
    lines.append(
        f"{plural(n, 'model')}, {plural(results.n_episodes, 'episode')}"
        + (f" ({', '.join(extra)})" if extra else "")
    )
    return "\n".join(lines)


def no_runs(paths: Sequence[str | Path]) -> str:
    return (
        f"No finished runs under {', '.join(map(str, paths))} on {socket.gethostname()}.\n"
        "A run is a BrowserGym experiment dir with a summary_info.json, under a job "
        "dir with the launcher's config.yaml, or with the launcher's episode.json. "
        "Run this where the logs are (on a "
        "cluster login node it prints the ssh command that brings the page to your "
        "laptop), or copy just those files down first:\n"
        f"  {RSYNC}"
    )


def launch(paths: Sequence[str | Path], open_browser: bool = True) -> None:
    """After a local sweep (``launch_parallel_agents.py``): serve the page
    and open it. Only from a terminal, since serving blocks until Ctrl-C; from
    a batch job it prints the command instead. Never raises: a preview must
    not fail the sweep that just finished."""
    if not sys.stdout.isatty():
        print(f"See every model's results with:\n  {command(paths)}")
        return
    try:
        with Status() as status:
            results = collect(paths, status=status)
            if results.rows:
                status.step("Building the page")
                page = Page(results)
        if not results.rows:
            print(no_runs(paths))
            return
        print(summary(results))
        serve(page, open_browser=open_browser)
    except Exception as exc:  # noqa: BLE001
        print(
            f"Results preview failed: {type(exc).__name__}: {exc}\n"
            f"Retry with:\n  {command(paths)}",
            file=sys.stderr,
        )


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog=f"python -m {MODULE}",
        description=(
            "Rank the models behind every run under some directories by task "
            "success, one row per model. Serves the page and opens a browser; "
            "writes nothing unless --out is given."
        ),
    )
    parser.add_argument(
        "paths", nargs="*", type=Path,
        help=f"directories to search for runs, however nested (default: {DEFAULT_LOGS}/)",
    )  # fmt: skip
    parser.add_argument(
        "--agent", action="append", default=[], metavar="GLOB",
        help="only this model (display or agent config name; glob ok; repeatable)",
    )  # fmt: skip
    parser.add_argument(
        "--task", action="append", default=[], metavar="GLOB",
        help="only this task (glob ok, e.g. 'todo_*'; repeatable)",
    )  # fmt: skip
    parser.add_argument(
        "--tba", action="append", default=[], metavar="NAME",
        help="list a model that has no finished runs yet as a faded TBA row "
        "(display or agent config name; comma-separated or repeatable). Agents "
        "named in a recorded sweep command are listed without it",
    )  # fmt: skip
    parser.add_argument(
        "--out", type=Path, default=None, metavar="FILE",
        help="write the page to FILE (.html or .pdf) and exit instead of serving it",
    )  # fmt: skip
    parser.add_argument("--no-open", action="store_true", help="serve, but don't open a browser")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument(
        "--background-seed", type=int, default=None,
        help="fix the halftone background (default: a new one each run)",
    )  # fmt: skip
    parser.add_argument("-v", "--verbose", action="store_true", help="list every skipped run")
    args = parser.parse_args(argv)

    paths = args.paths or [DEFAULT_LOGS]
    with Status() as status:
        results = collect(paths, args.agent, args.task, status=status)
    if status.enabled:
        print(f"Scanned and read the runs in {status.elapsed:.1f}s", file=sys.stderr)
    shown = results.skipped if args.verbose else results.skipped[:_SHOW_SKIPPED]
    for where, why in shown:
        print(f"skipped {where}: {why}", file=sys.stderr)
    if len(results.skipped) > len(shown):
        print(
            f"... and {len(results.skipped) - len(shown)} more skipped (-v lists them)",
            file=sys.stderr,
        )
    tba = [n.strip() for arg in args.tba for n in arg.split(",") if n.strip()]
    if not results.rows and not tba:
        print(no_runs(paths), file=sys.stderr)
        return 1
    if results.rows:
        print(summary(results))
    with Status() as status:
        status.step("Building the page")
        page = Page(results, args.background_seed, tba)
    coming = [e["name"] for tab in page.doc["suites"].values() for e in tab["tba"]]
    if coming:
        print(f"TBA (no finished runs yet): {', '.join(coming)}")
    if args.out:
        with Status() as status:
            pdf = Path(args.out).suffix.lower() == ".pdf"
            status.step("Rendering the PDF with Chromium" if pdf else "Writing")
            out = page.write(args.out)
        print(f"wrote {out}")
        return 0
    serve(page, args.host, args.port, open_browser=not args.no_open)
    return 0
