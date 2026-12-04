"""Shared entry points for task and agent sweeps, locally or on SLURM.

A local sweep runs its jobs one after another in this process, or ``shards``
at a time in worker processes (:func:`run_sharded`); ``serve=vllm`` starts the
agent's model server beside it for the length of the sweep
(:mod:`open_apps.serve`).
"""

from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from contextlib import contextmanager
import json
import multiprocessing
import os
from pathlib import Path
import sys
import tempfile
import traceback
from typing import Callable, Iterator, Optional, Sequence
import warnings

import hydra
import submitit
from hydra.core.hydra_config import HydraConfig
from hydra.core.override_parser.overrides_parser import OverridesParser
from omegaconf import DictConfig, OmegaConf, open_dict

from open_apps.launcher import AgentLauncher, freeze_recording_dir
from open_apps.results_preview.progress import Status


def normalize_cli_args(arguments: Sequence[str]) -> list[str]:
    """Translate comma selectors into ordinary Hydra overrides."""
    if "-m" in arguments or "--multirun" in arguments:
        if any(argument.startswith("agents=") for argument in arguments):
            raise ValueError("agents= selects a parallel sweep; omit --multirun")
        return list(arguments)

    parser = OverridesParser.create()
    agent_sweep = any(argument.startswith("agents=") for argument in arguments)
    normalized = []
    selectors = []
    for argument in arguments:
        key, separator, value = argument.partition("=")
        if not separator or key not in ("tasks", "agents"):
            normalized.append(argument)
            continue
        override = parser.parse_override(argument)
        if key == "tasks" and not override.is_sweep_override() and not agent_sweep:
            normalized.append(f"tasks={value.removesuffix('.yaml')}")
            continue
        values = (
            list(override.sweep_iterator())
            if override.is_sweep_override()
            else override.value()
        )
        if not isinstance(values, list):
            values = [values]
        if not values or any(
            not isinstance(value, str) or not value for value in values
        ):
            raise ValueError(f"{key}= requires nonempty config names")
        values = [value.removesuffix(".yaml") for value in values]
        field = "task_configs" if key == "tasks" else "agent_configs"
        selectors.append(f"++parallel_tasks.{field}={json.dumps(values)}")
        normalized.append(f"{'tasks' if key == 'tasks' else 'agent'}={values[0]}")
        if key == "tasks" and not any(
            argument.startswith("parallel_tasks.task_names=") for argument in arguments
        ):
            selectors.append("parallel_tasks.task_names=all")
    if any(argument.startswith("agents=") for argument in arguments) and any(
        argument.startswith("agent=") for argument in arguments
    ):
        raise ValueError("Choose either agent= or agents=, not both")
    insertion_point = next(
        (
            index
            for index, argument in enumerate(normalized)
            if "=" in argument and not argument.startswith("-")
        ),
        len(normalized),
    )
    return [*normalized[:insertion_point], *selectors, *normalized[insertion_point:]]


def create_job_configs(
    config: DictConfig,
    cli_overrides: Sequence[str] | None = None,
    config_name: str | None = None,
) -> list[DictConfig]:
    """Compose the sweep and give every job independent logs and databases."""
    if cli_overrides is None or config_name is None:
        hydra_config = HydraConfig.get()
        if cli_overrides is None:
            cli_overrides = [
                *hydra_config.overrides.task,
                *[
                    override
                    for override in hydra_config.overrides.get("hydra", [])
                    if override.startswith("hydra.searchpath=")
                ],
            ]
        if config_name is None:
            config_name = hydra_config.job.config_name
    groups = {}
    if HydraConfig.initialized():
        groups.update(HydraConfig.get().get("runtime", {}).get("choices", {}))
    parser = OverridesParser.create()
    for override in cli_overrides:
        key = override.partition("=")[0].lstrip("+")
        if key in ("tasks", "agent"):
            value = parser.parse_override(override).value()
            if isinstance(value, str):
                groups[key] = value.removesuffix(".yaml")
    freeze_recording_dir(config)
    jobs = hydra.utils.instantiate(config.parallel_tasks).create_configs(
        default_config=config, cli_overrides=cli_overrides, config_name=config_name
    )
    logs_dir = Path(hydra.utils.to_absolute_path(str(config.logs_dir))).resolve()
    for job_id, job_config in enumerate(jobs):
        with open_dict(job_config):
            job_config.job_id = job_id
            job_config.num_jobs = len(jobs)
            job_config.logs_dir = str(logs_dir / str(job_id))
            job_config.databases_dir = f"{job_config.logs_dir}/databases"
            job_config.task_config_name = (
                job_config.get("task_config_name") or groups.get("tasks")
            )
            job_config.agent_config_name = (
                job_config.get("agent_config_name") or groups.get("agent")
            )
    return jobs


def run_task(
    config: DictConfig, launcher_class: type[AgentLauncher] = AgentLauncher
) -> None:
    launcher_class(config).launch()


def run_locally(
    config: DictConfig,
    parallel_configs: list[DictConfig],
    num_jobs: int,
    launcher_class: type[AgentLauncher] = AgentLauncher,
    check: Optional[Callable[[], None]] = None,
) -> None:
    for job_config in parallel_configs:
        if check is not None:
            check()
        print(f"\n=== Running local job {job_config.job_id + 1}/{num_jobs} ===")
        run_task(job_config, launcher_class)
    print(f"\nFinished {num_jobs} local jobs.")


def job_log(job_config: DictConfig) -> Path:
    return Path(job_config.logs_dir) / "job.log"


def run_logged(
    job_config: DictConfig, launcher_class: type[AgentLauncher] = AgentLauncher
) -> Optional[str]:
    """Run one job in a shard worker, everything it prints (the web app's
    output too) in its ``job.log``. Returns its error, or None: one failed
    episode must not stop the others."""
    log = job_log(job_config)
    log.parent.mkdir(parents=True, exist_ok=True)
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    streams = sys.stdout, sys.stderr
    try:
        with open(log, "a", buffering=1) as out:
            # The file descriptors for the web app and anything else started
            # here; sys.stdout/err for Python's own prints.
            os.dup2(out.fileno(), 1)
            os.dup2(out.fileno(), 2)
            sys.stdout = sys.stderr = out
            try:
                run_task(job_config, launcher_class)
                return None
            except Exception as exc:  # noqa: BLE001 -- reported, the sweep goes on
                traceback.print_exc()
                return f"{type(exc).__name__}: {exc}".splitlines()[0][:300]
            finally:
                out.flush()
    finally:
        sys.stdout, sys.stderr = streams
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        os.close(saved[0])
        os.close(saved[1])


def _label(job_config: DictConfig) -> str:
    return f"job {job_config.job_id} ({job_config.task_name})"


def run_sharded(
    parallel_configs: list[DictConfig],
    shards: int,
    launcher_class: type[AgentLauncher] = AgentLauncher,
    check: Optional[Callable[[], None]] = None,
    start_method: str = "spawn",
) -> list[tuple[DictConfig, str]]:
    """Run the jobs ``shards`` at a time, each in a worker process with its
    own web app (ports are offset by job id), and return the ones that failed
    with their errors. A status line counts the episodes done on a terminal; a
    log (sbatch) gets a line per finished job. ``check`` runs every few
    seconds and stops the sweep by raising (the model server died)."""
    failures: list[tuple[DictConfig, str]] = []
    total = len(parallel_configs)
    pool = ProcessPoolExecutor(
        max_workers=min(shards, total) or 1,
        mp_context=multiprocessing.get_context(start_method),
    )
    print(f"Running {total} jobs, {shards} at a time; each job's output is in its job.log")
    sys.stdout.flush()
    try:
        with Status() as status:
            status.step("Episodes", total=total)
            pending = {
                pool.submit(run_logged, job, launcher_class): job for job in parallel_configs
            }
            done_count = 0
            while pending:
                done, _ = wait(pending, timeout=5, return_when=FIRST_COMPLETED)
                for future in done:
                    job = pending.pop(future)
                    done_count += 1
                    try:
                        error = future.result()
                    except Exception as exc:  # noqa: BLE001 -- the worker itself died
                        error = f"worker died: {type(exc).__name__}: {exc}"
                    status.advance(failed=1 if error else 0)
                    if error:
                        failures.append((job, error))
                        status.note(f"{_label(job)} failed: {error}\n  log: {job_log(job)}")
                    elif not status.enabled:
                        status.note(f"[{done_count}/{total}] {_label(job)} done")
                if check is not None:
                    check()
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    print(f"Finished {total} local jobs, {len(failures)} failed.")
    return failures


@contextmanager
def served(config: DictConfig, jobs: list[DictConfig]) -> Iterator[Optional[object]]:
    """With ``serve=vllm``, the model server for the jobs' self-hosted agent,
    every such job pointed at it; else nothing."""
    serve = config.get("serve")
    if not serve:
        yield None
        return
    from open_apps.serve import VLLM_CLIENTS, served_model, vllm_server

    model = served_model(jobs)
    if model is None:
        print("serve=vllm: no job uses a self-hosted (vLLM) agent; nothing to serve")
        yield None
        return
    vllm_jobs = [j for j in jobs if str(j.agent.get("client_type", "")) in VLLM_CLIENTS]
    api_key = str(vllm_jobs[0].agent.get("api_key") or "AMI_RULZ")
    with vllm_server(serve, model, api_key, Path(config.logs_dir) / "vllm.log") as server:
        for job in vllm_jobs:
            with open_dict(job):
                job.agent.hostname = "127.0.0.1"
                job.agent.port = str(server.port)
        yield server


def run_via_slurm(
    config: DictConfig,
    parallel_configs: list[DictConfig],
    num_jobs: int,
    sweep_dir: str | Path,
    launcher_class: type[AgentLauncher] = AgentLauncher,
) -> list[submitit.Job]:
    executor = submitit.AutoExecutor(folder=sweep_dir, cluster="slurm")
    executor.update_parameters(**config.get("slurm_sweep_launcher", {}))
    with executor.batch():
        jobs = [
            executor.submit(run_task, job_config, launcher_class)
            for job_config in parallel_configs
        ]
    print(f"Submitted {num_jobs} SLURM jobs: {', '.join(job.job_id for job in jobs)}")
    print(f"SLURM output in {sweep_dir}")
    return jobs


def launch_parallel(
    config: DictConfig, launcher_class: type[AgentLauncher] = AgentLauncher
) -> list[submitit.Job]:
    """Run a sweep using an importable launcher class, including downstream ones."""
    cluster = config.get("cluster")
    if cluster not in ("local", "slurm"):
        raise ValueError(f"cluster={cluster} is not supported for parallel agents")
    logs_template = OmegaConf.to_container(config, resolve=False).get("logs_dir")
    if isinstance(logs_template, str) and (
        "${job_id}" in logs_template or "${agent." in logs_template
    ):
        warnings.warn(
            "logs_dir is resolved once in the parent. References to job_id or "
            "agent.* use the parent values for every job. Use a sweep-level "
            "logs root; run and job subdirectories are added automatically.",
            UserWarning,
            stacklevel=2,
        )
    shards = int(config.get("shards") or 1)
    if shards < 1:
        raise ValueError(f"shards={shards}: run at least one job at a time")
    if config.get("serve") and cluster != "local":
        raise ValueError(
            "serve=vllm starts the server beside local jobs (mode=local). For a SLURM "
            "sweep, start it with scripts/serve_vllm.sbatch and pass agent.hostname=<node>."
        )
    logs_root = Path(hydra.utils.to_absolute_path(str(config.logs_dir))).resolve()
    logs_root.mkdir(parents=True, exist_ok=True)
    config.logs_dir = tempfile.mkdtemp(prefix="run-", dir=logs_root)
    Path(config.logs_dir).chmod(0o755)
    print(f"Run directory: {config.logs_dir}")
    jobs = create_job_configs(config)
    for job_config in jobs:
        catalog = job_config.get("task_config_name")
        task_label = f"{catalog}/{job_config.task_name}" if catalog else job_config.task_name
        agent_label = job_config.get("agent_config_name") or OmegaConf.to_container(
            job_config.agent, resolve=False
        ).get("model_pretty_name", "agent")
        print(
            f"job {job_config.job_id}: {task_label} {agent_label} "
            f"{list(job_config.app_overrides)}"
        )
    # The configured root's parent holds this sweep beside earlier ones
    # (log_outputs/ by default), so the preview ranks the new runs among them.
    preview_root = logs_root.parent
    if cluster == "local":
        with served(config, jobs) as server:
            check = server.check if server is not None else None
            if shards > 1:
                run_sharded(jobs, shards, launcher_class, check)
            else:
                run_locally(config, jobs, len(jobs), launcher_class, check)
        if config.get("open_leaderboard", True):
            from open_apps.results_preview import launch

            launch([preview_root])
        return []
    sweep_dir = Path(config.logs_dir) / "slurm"
    submitted = run_via_slurm(config, jobs, len(jobs), sweep_dir, launcher_class)
    if config.get("open_leaderboard", True):
        from open_apps.results_preview.cli import command

        print(f"When the jobs finish, rank every model's runs with:\n  {command([preview_root])}")
    return submitted
