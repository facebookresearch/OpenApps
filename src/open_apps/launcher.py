"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""

"""
Orchestrates the configs to launch the web envirnoment,
task, and agent.
"""

import contextlib
import json
import os
import random
import re
import shutil
import signal
import socket
import subprocess
import time
import urllib.parse  # Add this import
import urllib.request
from pathlib import Path

# Standard library imports
from subprocess import PIPE
from time import sleep
from typing import Optional

import browsergym
import git
import hydra
import wandb
import yaml
from browsergym.experiments import ExpArgs, get_exp_result
from fasthtml.common import serve

# Third-party imports
from omegaconf import DictConfig, OmegaConf

# Project-specific imports
from open_apps.apps.availability import (
    onlineshop_unavailable_reason,
    require_files,
    task_needs_onlineshop,
)
from open_apps.apps.start_page.main import initialize_routes_and_configure_task
from open_apps.lifeline import LIFELINE_FD_ENV, open_lifeline, watch_lifeline_from_env
from open_apps.preview import open_preview
from open_apps.tasks.add_tasks_to_browsergym import register_tasks_with_browsergym
from open_apps.tasks.tasks import Task
from open_apps.utils import merge_plus_keys

# Note: the "now" interpolation resolver (used as ${now:...} in the configs)
# is provided by Hydra's own setup at run/compose time, so we don't register
# one here. (A local registration previously lived here but was shadowed by
# Hydra's and never actually ran.)


def _absolute_path(value) -> Path:
    """Resolve a path from config the way the user meant it.

    Hydra ``chdir``s into the run directory before any of this executes, so a
    relative path typed on the command line has to be resolved against the
    directory the command was launched from, not the one we are in now.
    Outside a Hydra context (tests, direct instantiation) cwd is still right.
    """
    if hydra.core.hydra_config.HydraConfig.initialized():
        return Path(hydra.utils.to_absolute_path(str(value))).expanduser().resolve()
    return Path(str(value)).expanduser().resolve()


def _filename_safe(text: str) -> str:
    """Keep a recording's file name portable: no slashes, spaces or shell
    metacharacters from a task or model name (``Qwen/Qwen3-VL``)."""
    return re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")


def freeze_recording_dir(config: DictConfig) -> None:
    """Pin ``record_video_dir`` to an absolute path, in place.

    Call once, in the process the user launched, before any job config is
    derived from ``config``. It matters for two reasons:

    * ``record_video_dir`` defaults to ``${logs_dir}/recordings``, and a local
      sweep rewrites each job's ``logs_dir`` to ``<logs_dir>/<job>``. Left as an
      interpolation, every job would record into its own folder; frozen, a
      sweep's videos share one.
    * SLURM jobs are unpickled on a compute node with no Hydra context, in
      whatever directory Hydra had changed into. A relative path resolved
      there means nothing the user typed.

    A no-op when recording is off or the key is absent.
    """
    if not config.get("record_video") or "record_video_dir" not in config:
        return
    value = config.record_video_dir or Path(config.logs_dir) / "recordings"
    config.record_video_dir = str(_absolute_path(value))


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        # Something in the group belongs to another user; it still exists.
        return True


@contextlib.contextmanager
def sigint_deferred():
    """Ignore Ctrl-C for the duration (main thread only; elsewhere a no-op).

    For cleanup that must not be cut short: one Ctrl-C under ``uv run``
    arrives twice (the terminal signals the group and uv forwards it again),
    and the echo would otherwise land in the middle of stopping the web app.
    """
    try:
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
    except ValueError:  # not the main thread
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)


def stop_process_group(process: subprocess.Popen, timeout: float = 10.0) -> None:
    """Stop ``process`` and everything it started: SIGTERM, then SIGKILL.

    The web app is launched as ``bash -c "source ... && uv run launch.py ..."``
    with ``start_new_session=True``, so ``process`` is the bash wrapper and the
    leader of its own process group. ``process.terminate()`` signals only that
    wrapper: bash exits, and ``uv`` and the web server under it are reparented
    to init and keep serving -- holding their port, and memory, until someone
    kills them by hand. Signalling the group reaches all three.

    Waits on the *group*, not on ``process``: bash can exit long before the
    server it started does, and returning then would leave the server running.
    """
    pgid = process.pid  # start_new_session makes the leader's pid the pgid
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(pgid, sig)
        except ProcessLookupError:
            break  # nothing left in the group
        deadline = time.monotonic() + timeout
        # poll() reaps the wrapper once it exits. Until then it is a zombie,
        # and a zombie still counts as a member of the group.
        while process.poll() is None or _group_alive(pgid):
            if time.monotonic() >= deadline:
                break
            time.sleep(0.2)
        else:
            break
        if sig is signal.SIGTERM:
            print("OpenApps did not stop on SIGTERM; killing it.")


class OpenAppsLauncher:
    def __init__(self, config: DictConfig):
        self.config = config
        self.web_app_host = "localhost"
        OmegaConf.resolve(self.config)

        # Merge any '+' prefixed keys with their base keys
        self.config = merge_plus_keys(self.config)
        random.seed(self.config.seed)

        configured_port = self.config.get("web_app_port")
        self.web_app_port = (
            int(configured_port)
            if configured_port is not None
            else self.pick_empty_port(start_port=5001 + self._job_port_offset())
        )
        print(f"Using port {self.web_app_port} for the web app")
        self.web_app_url = f"http://{self.web_app_host}:{self.web_app_port}"
        print("Web app hostname is: ", self.web_app_url)
        self.config.logs_dir = str(_absolute_path(self.config.logs_dir))
        # After logs_dir, which the default destination interpolates.
        freeze_recording_dir(self.config)

        if self.config.get("apps"):
            for app_name, app_config in self.config.apps.items():
                if (
                    app_config
                    and isinstance(app_config, DictConfig)
                    and app_config.get("database_path")
                ):
                    # The app_config.database_path after initial OmegaConf.resolve might be
                    # something like "experiment_logs/DATE/databases/calendar.db".
                    # We take the filename/last component and join it with the absolute databases_dir.
                    db_file_or_dir_name = Path(app_config.database_path).name
                    app_config.database_path = str(
                        Path(self.config.databases_dir) / db_file_or_dir_name
                    )

        self.config_path = Path(self.config.logs_dir) / "config.yaml"
        self.save_config()
        if config.use_wandb:
            self.wandb_logger = self.setup_wandb()
            self.wandb_logger.log({"web_app_url": self.web_app_url})

    def setup_wandb(self):
        config_dict = yaml.safe_load(OmegaConf.to_yaml(self.config, resolve=True))
        print("logging to: ", config_dict["logs_dir"])
        git_hash = self.get_git_hash()
        config_dict["git_hash"] = git_hash
        job_logs_dir = os.getcwd()
        config_dict["job_logs_dir"] = job_logs_dir
        # increase timeout per wandb folks' suggestion
        # to avoid FAIR cluster network issues
        os.environ["WANDB_INIT_TIMEOUT"] = "60"
        # model_pretty_name is the display name every agent config sets for
        # exactly this purpose; model_name is the raw HF repo path, which drags
        # the org prefix (e.g. "ByteDance-Seed/") into the run name.
        agent_name = (
            self.config.agent.get("model_pretty_name")
            or self.config.agent.get("model_name")
            or self.config.agent.get("agent_name")
            or "agent"
        )
        run_name = agent_name
        task_name = self.config.get("task_name")
        if task_name:
            run_name = f"{run_name}-{task_name}"
        # Set only by a sweep with parallel_tasks.repeats > 1.
        if self.config.get("repeat") is not None:
            run_name = f"{run_name}-r{self.config.repeat}"

        logger = wandb.init(
            **self.config.wandb,
            name=run_name,
            config=config_dict,
            settings={"start_method": "fork"},
        )
        return logger

    def get_git_hash(self) -> Optional[str]:
        try:
            repo = git.Repo(Path(__file__).parent.parent.parent.resolve())
            sha = repo.head.object.hexsha
            print("git hash", sha)
            return sha
        except Exception as e:
            print(e)
            print("not able to find git hash")

    def save_config(self):
        # replaces in place
        Path(self.config_path).parent.mkdir(parents=True, exist_ok=True)
        # check if the config file already exists
        if os.path.exists(self.config_path):
            return
        with open(self.config_path, mode="w") as fp:
            OmegaConf.save(config=self.config, f=fp)
        print("configs saved to ", self.config_path)

    def _job_port_offset(self) -> int:
        """Offset port ranges per parallel job so siblings don't collide.

        Each job gets a 100-port window starting at ``5001 + job_id*100``,
        wrapping every 500 jobs. Unwrapped, job 606 and up would start the
        search above 65535 and get no window of its own -- only a random
        OS-assigned port, which then sits unbound until the app subprocess
        binds it -- and agent and task-file sweeps reach that size easily
        (longer_horizon x 2 agents x 2 variations is 400+ jobs). Jobs 500
        apart sharing a window only matters if both are alive on one machine
        at once, and the sibling-job guard catches that case.
        """
        job_id = int(self.config.get("job_id", 0) or 0)
        return (job_id % 500) * 100

    def pick_empty_port(self, start_port=5001) -> int:
        """
        Checks if a port in the specified range is available; if not, finds and returns another available port.

        Args:
            port_range (tuple): A range of ports to prioritize (start, end).

        Returns:
            int: An available port.
        """
        port_range = list(range(start_port, min(start_port + 1000, 65536)))
        port_range = self._remove_unsafe_ports(port_range)

        for port in port_range:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                try:
                    s.bind(("", port))  # try binding to the port
                    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                    print(f"Port {port} is available.")
                    return port
                except OSError:
                    print(f"Port {port} is not available.")

        # If no port in the range is available, bind to any available port
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("", 0))  # Bind to any available port
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            available_port = s.getsockname()[1]
            print(
                f"No ports in range {port_range} are available. Using port {available_port}."
            )
            return available_port

    def _remove_unsafe_ports(self, port_range: list[int]) -> list[int]:
        """Removes ports considered unsafe by Chrome."""
        for unsafe_port in [5060, 5061]:
            if unsafe_port in port_range:
                port_range.remove(unsafe_port)
                port_range.append(port_range[-1] + 1)
        return port_range

    def launch_apps(self):
        print("Browser Gym will start at this localhost: ", self.web_app_host)
        # Started by an agent run (launch_apps_via_shell): stop when it is
        # gone, even if it never gets to stop us (open_apps.lifeline).
        # launch.py already started watching before its imports, which took
        # the variable; this covers launch_apps() called any other way.
        watch_lifeline_from_env()

        initialize_routes_and_configure_task(self.config.apps)

        # Open a window on the apps, sized like `config/device/`. Off whenever
        # something other than a person is driving: `headless=True` is passed
        # by launch_apps_via_shell (agent runs) and by save_screenshots.py,
        # both of which bring their own browser.
        if not self.config.get("headless", False):
            url = f"http://{self.web_app_host}:{self.web_app_port}/"
            open_preview(url, self.config.get("device"))

        serve(
            appname="launch",
            reload=False,
            port=self.web_app_port,
            host=self.web_app_host,
        )
        sleep(12)

    def launch_apps_via_shell(self):
        file_dir = os.path.dirname(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        )

        abs_config_file_path = self.config_path.resolve()
        config_dir_for_subprocess = abs_config_file_path.parent
        config_name_for_subprocess = abs_config_file_path.name

        venv_activate_script = Path(file_dir) / ".venv" / "bin" / "activate"
        command = (
            f"source '{venv_activate_script}' && "
            f"cd '{file_dir}' && "
            f"uv run launch.py --config-path '{config_dir_for_subprocess}' "
            f"--config-name '{config_name_for_subprocess}' use_wandb=False headless=True "
            f"++web_app_port={self.web_app_port}"
        )
        print("Launching web app with command: ", command)
        # Redirect the web app's output to a file rather than an unread PIPE.
        # An unread PIPE fills its OS buffer (~64KB) and blocks the web server
        # on write, wedging the whole run so the process never exits.
        webapp_log_path = Path(self.config.logs_dir) / "webapp.log"
        self._webapp_log_fh = open(webapp_log_path, "a")
        # The web app's lifeline: it stops itself once this process is gone
        # (open_apps.lifeline), so a run that is killed outright -- and so
        # never reaches cleanup() -- does not leave it serving.
        lifeline_read, self._lifeline = open_lifeline()
        try:
            process = subprocess.Popen(
                command,
                shell=True,
                stdout=self._webapp_log_fh,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                executable="/bin/bash",  # Use bash explicitly for 'source' command
                pass_fds=(lifeline_read,),
                env={**os.environ, LIFELINE_FD_ENV: str(lifeline_read)},
            )
        finally:
            os.close(lifeline_read)
        return process

    def is_app_running(self) -> bool:
        """Checks the web app is up AND is the one launched by this job.

        Because parallel jobs on the same SLURM node share ``localhost``, a
        port-bind race can leave a sibling job's web app answering on this
        job's port. We guard against that by reading ``/environment_variables``
        (served by ``start_page/main.py``) and confirming the response
        mentions our ``databases_dir`` — a per-job unique path.
        """
        try:
            response = urllib.request.urlopen(
                self.web_app_url + "/environment_variables", timeout=10
            )
            if response.status != 200:
                return False
            body = response.read().decode("utf-8", errors="replace")
            expected = self.config.databases_dir
            if expected not in body:
                print(
                    f"Web app on {self.web_app_url} is serving a DIFFERENT job's "
                    f"config (expected databases_dir={expected!r}). "
                    "Another job's process must own this port."
                )
                return False
            print("Web app main page is running properly...")
            return True
        except Exception as e:
            print(f"Web app is not running on {self.web_app_url} as expected: {e}")
            return False

    def launch(self):
        self.launch_apps()
        print("experiment finished")


class AgentLauncher(OpenAppsLauncher):
    # Web-app startup (see `start_apps`). Defaults here; each is an optional
    # config key, like `web_app_port`: `+app_start_attempts=5`.
    #: Web-app starts to try when the chosen port turns out to be taken.
    app_start_attempts: int = 3
    #: Seconds to let the web app start before polling it.
    app_head_start_s: float = 30

    def __init__(self, config: DictConfig):
        super().__init__(config)
        self.app_start_attempts = int(self.config.get("app_start_attempts", self.app_start_attempts))
        self.app_head_start_s = float(self.config.get("app_head_start_s", self.app_head_start_s))

    def _log_agent_results_to_wandb(self, exp_record: dict, exp_result):
        keys_to_save = [
            "n_steps",
            "cum_reward",
            "stats.cum_steps",
            "stats.cum_step_elapsed",
            "stats.max_step_elapsed",
            "stats.cum_agent_elapsed",
            "stats.max_agent_elapsed",
            "terminated",
        ]
        for key in keys_to_save:
            # Only log if key exists in exp_record (avoid KeyError on failed runs)
            if key in exp_record:
                wandb.log({key: exp_record[key]})
        # Single value per run for report aggregation (accuracy = mean success).
        # BrowserGym emits a terminal reward of 1.0 on task success, else 0.
        cum_reward = float(exp_record.get("cum_reward") or 0.0)
        wandb.run.summary["cum_reward"] = cum_reward
        wandb.run.summary["success"] = int(cum_reward >= 1.0)

        # Why the run failed, if it did. Both come from `summary_info.json` via
        # `get_exp_record`, and without them a crashed episode reaches W&B as
        # an empty actions table and a zero reward -- indistinguishable from an
        # agent that ran and got everything wrong. The stack trace is truncated
        # because a summary value is rendered on one line in the runs table;
        # the full text stays in the exp dir, which `job_logs_dir` points at.
        err_msg = exp_record.get("err_msg")
        wandb.run.summary["errored"] = int(bool(err_msg))
        if err_msg:
            wandb.run.summary["err_msg"] = str(err_msg)
            stack_trace = exp_record.get("stack_trace")
            if stack_trace:
                wandb.run.summary["stack_trace"] = str(stack_trace)[-2000:]
        steps_info = exp_result.steps_info

        def action_error(i: int) -> str:
            """BrowserGym's ``last_action_error`` for the action taken at step ``i``.

            An observation describes the state *after* the preceding action, so
            the error raised by ``steps_info[i].action`` lands in
            ``steps_info[i + 1].obs``, not in step ``i``'s own obs. Without
            this shift the column would blame each failure on the next action.
            The final step has no successor (the loop ended), so its action —
            if any — has no recorded outcome.
            """
            if i + 1 >= len(steps_info):
                return ""
            next_obs = steps_info[i + 1].obs
            return str(next_obs.get("last_action_error", "") if next_obs else "")

        actions_data = [
            [
                i,
                str(step_info.action),
                str(step_info.obs.get("open_pages_urls") if step_info.obs else None),
                str(
                    step_info.agent_info.get("think")
                    if step_info.agent_info
                    else None
                ),
                # Whether the environment actually accepted the action. Agents
                # routinely narrate success in `think` for a click that never
                # landed, so without this the table reads as a win either way.
                action_error(i),
            ]
            for i, step_info in enumerate(steps_info)
        ]

        actions_table = wandb.Table(
            data=actions_data,
            columns=[
                "step",
                "action",
                "open_pages_urls",
                "think",
                "last_action_error",
            ],
        )
        wandb.log({"actions": actions_table})
        print("logging screenshots to wandb")
        for i, screenshot in enumerate(exp_result.screenshots):
            wandb.log(
                {
                    "screenshot": wandb.Image(
                        screenshot,
                        caption=f"Step: {i}",
                    )
                }
            )
        # give some time for the screenshots to be uploaded
        sleep(20)  # seconds

    def setup_browsergym_task(self):
        # specifies goal and logic for reward
        task_name = self.config.task_name
        task_configs = self.config.tasks[task_name]
        task: Task = hydra.utils.instantiate(task_configs)
        register_tasks_with_browsergym(tasks=[task])

        self.config.browsergym_env_args.task_name = task.task_id
        self.config.browsergym_env_args.task_kwargs.base_url = self.web_app_url
        # instantiate browsergym task
        return hydra.utils.instantiate(self.config.browsergym_env_args)

    def _recording_dir(self) -> Optional[Path]:
        """Where this episode's video goes, or ``None`` when not recording.

        Recording is on when ``browsergym_env_args.record_video`` is, which
        follows the top-level ``record_video`` switch. The destination was
        frozen to an absolute path by :func:`freeze_recording_dir` in the
        process that was launched; resolving it again here is a no-op then,
        and a fallback for a launcher constructed some other way.
        """
        env_args = self.config.get("browsergym_env_args") or {}
        if not env_args.get("record_video", False):
            return None
        value = self.config.get("record_video_dir") or Path(self.config.logs_dir) / "recordings"
        return _absolute_path(value)

    def _save_recording(self, exp_dir: Path, exp_record: dict) -> Optional[Path]:
        """Copy the episode's video out of the experiment dir into the recordings dir.

        BrowserGym writes it to ``<exp_dir>/task_video/<random>.webm``, three
        levels into a timestamped tree and named by a hash. The copy is named
        for what it shows -- when, which task, which agent, whether it passed,
        which job -- so a folder of recordings can be skimmed without opening
        run logs. The original stays where AgentLab's tooling expects it.
        Hard-linked when the two are on one filesystem, so a sweep does not
        store every video twice; copied otherwise (node-local disk to a shared
        one, say).

        The name is claimed with an exclusive create, not an exists() check:
        `conduct.sh` runs several episodes of the same task concurrently with
        no job id, and two finishing in the same second must not overwrite
        each other.

        Runs for failed episodes too: a recording of the failure is usually
        the reason anyone wanted the recording.
        """
        target_dir = self._recording_dir()
        if target_dir is None:
            return None
        videos = sorted((Path(exp_dir) / "task_video").glob("*.webm"))
        if not videos:
            print(f"record_video is on but no video was written under {exp_dir}")
            return None
        source = videos[-1]

        outcome = "pass" if float(exp_record.get("cum_reward") or 0.0) >= 1.0 else "fail"
        agent_cfg = self.config.get("agent") or {}
        agent = agent_cfg.get("model_pretty_name") or agent_cfg.get("model_name") or ""
        job = self.config.get("job_id")
        stem = "_".join(
            _filename_safe(str(part))
            for part in (
                time.strftime("%Y-%m-%d_%H-%M-%S"),
                self.config.task_name,
                agent,
                outcome,
                f"job{job}" if job is not None else "",
            )
            if part
        )
        target_dir.mkdir(parents=True, exist_ok=True)
        for n in range(1000):
            target = target_dir / (f"{stem}.webm" if n == 0 else f"{stem}-{n}.webm")
            try:
                os.link(source, target)
            except FileExistsError:
                continue
            except OSError:
                # Different filesystems, or links not supported: copy into a
                # file we created exclusively, so the name is still ours alone.
                try:
                    with open(source, "rb") as src, open(target, "xb") as dst:
                        shutil.copyfileobj(src, dst)
                except FileExistsError:
                    continue
            print(f"Recording saved to {target}")
            return target
        print(f"Could not find a free name for the recording in {target_dir}")
        return None

    def _record_geocoder_stats(self, exp_dir: Path) -> dict | None:
        """Save how the maps app answered this episode's place searches.

        Read from the web app's unscored `/maps/geocoder_stats` (gazetteer and
        cache hits, network answers, empty results, failures after retries)
        into `<exp_dir>/geocoder_stats.json`, next to `summary_info.json`.
        Without it, a save-place episode the geocoder failed scores exactly
        like one the agent fumbled. `None` when the maps app is not served
        or does not answer; the episode's result never depends on this.
        """
        url = self.web_app_url + "/maps/geocoder_stats"
        try:
            with urllib.request.urlopen(url, timeout=5) as response:
                stats = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError) as e:
            print(f"No geocoder stats from {url}: {e}")
            return None
        (Path(exp_dir) / "geocoder_stats.json").write_text(json.dumps(stats, indent=2))
        print(f"geocoder_stats: {stats}")
        return stats

    def launch_agent(self):
        """Launches the agent to perform the task in the OpenApps environment."""
        self.agent_args = hydra.utils.instantiate(self.config.agent)
        self.browser_gym_task = self.setup_browsergym_task()

        # Runs agent in BrowserGym environment on task
        exp_args = ExpArgs(
            env_args=self.browser_gym_task,
            agent_args=self.agent_args,
        )

        # running and logging results
        exp_args.prepare(self.config.logs_dir)
        self.agent_args.save_dir = str(exp_args.exp_dir)
        exp_args.run()

        # loading and printing results
        exp_result = get_exp_result(exp_args.exp_dir)
        exp_record = exp_result.get_exp_record()

        print("Experiment Results")
        for key, val in exp_record.items():
            print(f"{key}: {val}")

        recording = self._save_recording(exp_args.exp_dir, exp_record)
        geocoder_stats = self._record_geocoder_stats(exp_args.exp_dir)

        if self.config.use_wandb:
            self._log_agent_results_to_wandb(exp_record, exp_result)
            # `geocoder/failed > 0` on a failed map episode marks the service,
            # not the agent, as a suspect.
            for outcome, count in (geocoder_stats or {}).items():
                wandb.run.summary[f"geocoder/{outcome}"] = count
            if recording is not None:
                wandb.log({"episode_video": wandb.Video(str(recording), format="webm")})
                wandb.run.summary["video_path"] = str(recording)

    def cleanup(self, apps_process: subprocess.Popen | None):
        if self.config.use_wandb:
            wandb.finish()
        if apps_process is not None:
            # Bounded (SIGKILL after 2 x 10 s), so it is safe to make it
            # uninterruptible: a Ctrl-C mid-stop would leave the web app serving.
            with sigint_deferred():
                stop_process_group(apps_process)
        print("OpenApps successfully stopped.")
        self._release_webapp_handles()

    def _release_webapp_handles(self) -> None:
        """Close the web app's lifeline and log handle, if open."""
        lifeline = getattr(self, "_lifeline", None)
        if lifeline is not None:
            os.close(lifeline)
            self._lifeline = None
        webapp_log_fh = getattr(self, "_webapp_log_fh", None)
        if webapp_log_fh is not None:
            webapp_log_fh.close()
            self._webapp_log_fh = None

    def _webapp_log_says_port_taken(self, offset: int) -> bool:
        """Whether this attempt's part of ``webapp.log`` (from ``offset``)
        reports a bind failure on its port."""
        log = Path(self.config.logs_dir) / "webapp.log"
        try:
            with open(log, errors="replace") as fh:
                fh.seek(offset)
                return "address already in use" in fh.read()
        except OSError:
            return False

    def _reset_databases(self) -> None:
        """Remove the job's databases dir, if it is inside its logs dir, so a
        restarted web app seeds every app afresh."""
        databases = Path(self.config.databases_dir).resolve()
        logs = Path(self.config.logs_dir).resolve()
        if databases != logs and logs in databases.parents and databases.is_dir():
            shutil.rmtree(databases)

    def start_apps(self) -> subprocess.Popen:
        """Start the web app and wait until it serves, on a fresh port if the
        chosen one was taken in the meantime.

        ``pick_empty_port`` only checks that a port is free; nothing holds it
        until the server binds, ~30 s later. Two jobs on one node with the
        same job id scan from the same port (``_job_port_offset``), so both can
        pick it and the second server dies on bind. Any other startup failure
        still raises at once.
        """
        log = Path(self.config.logs_dir) / "webapp.log"
        for attempt in range(1, self.app_start_attempts + 1):
            offset = log.stat().st_size if log.exists() else 0
            apps_process = self.launch_apps_via_shell()
            try:
                # `serve()` blocks, so there is no ready signal to wait on:
                # give the app a head start before polling.
                sleep(self.app_head_start_s)
                self.wait_until_apps_start(apps_process)
                return apps_process
            except RuntimeError:
                taken = apps_process.poll() is not None and self._webapp_log_says_port_taken(offset)
                stop_process_group(apps_process)
                self._release_webapp_handles()
                if not taken or attempt == self.app_start_attempts:
                    raise
                # The server seeds the job's databases before it binds, so the
                # next attempt would insert the same rows again (UNIQUE
                # constraint failed). Start it from an empty databases dir.
                self._reset_databases()
                self.web_app_port = self.pick_empty_port(start_port=self.web_app_port + 1)
                self.web_app_url = f"http://{self.web_app_host}:{self.web_app_port}"
                print(f"Port was taken before the web app bound it; retrying on {self.web_app_url}")
            except BaseException:
                # Ctrl-C or a sweep's SIGTERM mid-start: launch()'s `finally`
                # has no handle on this process yet, so stop it here.
                stop_process_group(apps_process)
                self._release_webapp_handles()
                raise
        raise AssertionError("unreachable")

    def wait_until_apps_start(self, apps_process, times_to_wait: int = 10):
        is_app_running = False
        for _ in range(times_to_wait):
            if self.is_app_running():
                is_app_running = True
                break
            print("Waiting for OpenApps to start...")
            sleep(10)
            # Do NOT call apps_process.communicate() here: it blocks until the
            # process exits, but the web server runs forever, so it would
            # deadlock. Just check the server didn't die during startup.
            if apps_process.poll() is not None:
                raise RuntimeError(
                    "Web app process exited before becoming ready; see "
                    f"{Path(self.config.logs_dir) / 'webapp.log'}"
                )
        if is_app_running:
            print("OpenApps is running, proceeding to run the agent.")
        else:
            raise RuntimeError(
                f"OpenApps failed to start on {self.web_app_url} within "
                f"{times_to_wait} attempts. Aborting to avoid scoring against "
                "a sibling job's web app."
            )

    def check_task_can_run(self):
        """Refuse a run without Files, or a task that needs the shop when this
        run does not serve it.

        Otherwise the agent spends every step looking for an app whose routes
        were never registered (or buys correctly and is scored on a receipt
        nowhere to be written), and the run reads as a model failure. Checked
        before the web app starts, so the mistake costs nothing.
        """
        require_files(self.config.apps)
        task_name = self.config.get("task_name")
        task_cfg = self.config.tasks.get(task_name) if task_name else None
        if not task_needs_onlineshop(task_cfg):
            return
        reason = onlineshop_unavailable_reason(self.config.apps)
        if reason:
            raise ValueError(
                f"Task {task_name!r} uses the online shop, but this run does not "
                f"serve it: {reason}. Drop that override, or pick a task that "
                f"does not touch the shop."
            )

    def launch(self):
        """
        Launches open apps environment and orchestrates agent to perform the task.
        """
        self.check_task_can_run()
        apps_process = None
        # `finally`, so the web app is stopped on every way out: a server that
        # never came up, an agent error, and Ctrl-C, which raises
        # KeyboardInterrupt and so slips past `except Exception`.
        try:
            apps_process = self.start_apps()
            # TODO: check if agent model is available in case of VLLM or API
            self.launch_agent()
        except Exception as e:
            print("Error during agent launch: ", e)
            raise
        finally:
            self.cleanup(apps_process)


if __name__ == "__main__":
    repo = git.Repo(Path(__file__).parent.parent.parent.resolve())
    sha = repo.head.object.hexsha
    print("git hash", sha)
