"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The web app retries on a fresh port when the one it picked was taken before it
could bind (two jobs on one node with the same job id scan from the same port),
and fails at once on any other startup error.
"""
import subprocess
import sys
from pathlib import Path

import pytest
from hydra import compose, initialize_config_dir
from hydra.core.global_hydra import GlobalHydra
from omegaconf import OmegaConf

from open_apps.launcher import AgentLauncher

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="POSIX process groups")


def _launcher(tmp_path, outcomes):
    """An AgentLauncher whose web app start plays ``outcomes`` in order:
    "taken" (exits after a bind error), "crash" (exits, other error), "ok",
    "interrupt" (still starting when Ctrl-C arrives)."""
    launcher = object.__new__(AgentLauncher)
    launcher.config = OmegaConf.create(
        {"logs_dir": str(tmp_path), "databases_dir": str(tmp_path / "databases"), "use_wandb": False}
    )
    launcher.web_app_host = "localhost"
    launcher.web_app_port = 14701
    launcher.web_app_url = "http://localhost:14701"
    launcher._webapp_log_fh = None
    launcher.app_head_start_s = 0
    started = []
    plan = iter(outcomes)

    def launch_apps_via_shell():
        outcome = next(plan)
        # The real server seeds its databases before binding; a second seed
        # into the same dir fails (UNIQUE constraint), as a leftover file shows.
        seeded = tmp_path / "databases" / "todo.db"
        if seeded.exists():
            outcome = "crash"
        seeded.parent.mkdir(exist_ok=True)
        seeded.write_text("rows")
        started.append((outcome, launcher.web_app_port))
        log = tmp_path / "webapp.log"
        with open(log, "a") as fh:
            if outcome == "taken":
                fh.write("ERROR:    [Errno 98] error while attempting to bind: address already in use\n")
            elif outcome == "crash":
                fh.write("Traceback: something else broke\n")
        code = "import time; time.sleep(600)" if outcome in ("ok", "interrupt") else "pass"
        launcher._webapp_log_fh = open(log, "a")
        return subprocess.Popen([sys.executable, "-c", code], start_new_session=True)

    def wait_until_apps_start(process, times_to_wait=10):
        if started[-1][0] == "interrupt":
            raise KeyboardInterrupt
        process.wait(timeout=10) if started[-1][0] not in ("ok",) else None
        if process.poll() is not None:
            raise RuntimeError("Web app process exited before becoming ready")

    launcher.launch_apps_via_shell = launch_apps_via_shell
    launcher.wait_until_apps_start = wait_until_apps_start
    launcher.pick_empty_port = lambda start_port: start_port + 6
    return launcher, started


def test_a_taken_port_is_retried_on_a_new_one(tmp_path):
    launcher, started = _launcher(tmp_path, ["taken", "ok"])
    process = launcher.start_apps()
    try:
        assert [o for o, _ in started] == ["taken", "ok"]
        assert started[1][1] != started[0][1]
        assert launcher.web_app_url == f"http://localhost:{started[1][1]}"
    finally:
        launcher.cleanup(process)


def test_any_other_startup_failure_raises_without_retrying(tmp_path):
    launcher, started = _launcher(tmp_path, ["crash", "ok"])
    with pytest.raises(RuntimeError):
        launcher.start_apps()
    assert [o for o, _ in started] == ["crash"]


def test_a_port_taken_every_time_gives_up_after_the_attempts(tmp_path):
    launcher, started = _launcher(tmp_path, ["taken"] * 3 + ["ok"])
    with pytest.raises(RuntimeError):
        launcher.start_apps()
    assert len(started) == launcher.app_start_attempts == 3


def test_a_bind_error_from_an_earlier_attempt_does_not_count_again(tmp_path):
    # The log is appended across attempts; only this attempt's part counts.
    launcher, started = _launcher(tmp_path, ["taken", "crash", "ok"])
    with pytest.raises(RuntimeError):
        launcher.start_apps()
    assert [o for o, _ in started] == ["taken", "crash"]


def test_ctrl_c_while_starting_stops_the_web_app(tmp_path):
    # launch()'s `finally` has no handle on a process start_apps() has not
    # returned yet, so start_apps() must stop it itself.
    launcher, started = _launcher(tmp_path, ["interrupt"])
    processes = []
    launch = launcher.launch_apps_via_shell
    launcher.launch_apps_via_shell = lambda: processes.append(launch()) or processes[-1]
    with pytest.raises(KeyboardInterrupt):
        launcher.start_apps()
    assert processes[0].poll() is not None
    assert launcher._webapp_log_fh is None


def test_a_retry_starts_from_empty_databases(tmp_path):
    # Without the reset, the second start finds the first one's rows and
    # crashes, so this would raise instead of returning.
    launcher, started = _launcher(tmp_path, ["taken", "ok"])
    process = launcher.start_apps()
    try:
        assert [o for o, _ in started] == ["taken", "ok"]
    finally:
        launcher.cleanup(process)


def test_the_databases_reset_stays_inside_the_logs_dir(tmp_path):
    launcher, _ = _launcher(tmp_path / "job", [])
    outside = tmp_path / "shared-databases"
    outside.mkdir()
    launcher.config.databases_dir = str(outside)
    launcher._reset_databases()
    assert outside.is_dir()


def _composed_launcher(tmp_path, *overrides):
    GlobalHydra.instance().clear()
    config_dir = str(Path(__file__).resolve().parent.parent / "config")
    with initialize_config_dir(version_base=None, config_dir=config_dir):
        config = compose(
            config_name="config",
            overrides=[f"logs_dir={tmp_path}", "+web_app_port=14701", *overrides],
        )
    return AgentLauncher(config)


def test_start_attempts_and_head_start_default_to_3_and_30_s(tmp_path):
    launcher = _composed_launcher(tmp_path)
    assert (launcher.app_start_attempts, launcher.app_head_start_s) == (3, 30)


def test_start_attempts_and_head_start_are_configurable(tmp_path):
    launcher = _composed_launcher(tmp_path, "+app_start_attempts=5", "+app_head_start_s=12")
    assert (launcher.app_start_attempts, launcher.app_head_start_s) == (5, 12)
