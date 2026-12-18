"""Real Hydra composition and backend boundaries for shared sweeps."""

from contextlib import contextmanager
import json
from pathlib import Path
import subprocess
import sys
import warnings

import pytest
from hydra import compose, initialize_config_dir
from omegaconf import OmegaConf

from open_apps import config_dir
from open_apps import parallel_launcher
from open_apps.launcher import OpenAppsLauncher
from open_apps.parallel_launcher import create_job_configs, normalize_cli_args


@pytest.fixture
def catalogs(tmp_path):
    (tmp_path / "tasks").mkdir()
    (tmp_path / "agent").mkdir()
    for name, app in (("sweep_a", "calendar"), ("sweep_b", "todo")):
        task = {
            "_target_": "open_apps.tasks.tasks.NavigateToAppTask",
            "goal": f"Navigate to {app}",
            "source_app": "start_page",
            "target_app": app,
        }
        OmegaConf.save(
            OmegaConf.create({"shared": task, f"{app}_only": task}),
            tmp_path / "tasks" / f"{name}.yaml",
        )
    OmegaConf.save(
        OmegaConf.create({"defaults": ["dummy", "_self_"], "model_pretty_name": "other"}),
        tmp_path / "agent" / "other.yaml",
    )
    return tmp_path


def compose_jobs(catalogs, *extra):
    overrides = normalize_cli_args([
        "tasks=sweep_a.yaml,sweep_b.yaml",
        "agents=dummy,other",
        f"hydra.searchpath=[file://{catalogs}]",
        f"logs_dir={catalogs}/logs",
        'parallel_tasks.app_variations=[[],["apps/theme=dark"]]',
        *extra,
    ])
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
        return config, create_job_configs(config, overrides, "config_parallel_tasks")


def test_files_agents_variations_and_overrides(catalogs):
    config, jobs = compose_jobs(
        catalogs, "apps.todo.title=CLI title", "browsergym_env_args.max_steps=3"
    )
    assert len(jobs) == 16
    assert len({job.logs_dir for job in jobs}) == len(jobs)
    assert len({job.databases_dir for job in jobs}) == len(jobs)
    assert [job.job_id for job in jobs] == list(range(16))
    assert all(job.num_jobs == 16 for job in jobs)
    assert all(job.apps.todo.title == "CLI title" for job in jobs)
    assert all(job.browsergym_env_args.max_steps == 3 for job in jobs)
    assert {job.agent.model_pretty_name for job in jobs} == {"dummy", "other"}
    shared = [job for job in jobs if job.task_name == "shared"]
    assert len(shared) == 8
    assert {job.tasks.shared.target_app for job in shared} == {"calendar", "todo"}
    assert [job.task_config_name for job in jobs[:8]] == ["sweep_a"] * 8
    assert all(job.logs_dir.startswith(str(catalogs / "logs")) for job in jobs)
    assert all(job.databases_dir == f"{job.logs_dir}/databases" for job in jobs)
    assert {job.apps.theme for job in jobs} != {config.apps.theme}


def test_subset_matches_each_file_without_merging(catalogs):
    _, jobs = compose_jobs(catalogs, "parallel_tasks.task_names=[shared]")
    assert len(jobs) == 8
    assert {job.task_config_name for job in jobs} == {"sweep_a", "sweep_b"}


def test_single_catalog_with_agents_selects_all_tasks(catalogs):
    overrides = normalize_cli_args([
        "tasks=original_tasks.yaml",
        "agents=dummy,other",
        f"hydra.searchpath=[file://{catalogs}]",
    ])
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
    assert len(config.tasks) == 31
    assert config.parallel_tasks.task_names == "all"
    assert list(config.parallel_tasks.task_configs) == ["original_tasks"]


def test_single_catalog_subset_keeps_catalog_and_agent_provenance(catalogs):
    overrides = normalize_cli_args([
        "tasks=original_tasks.yaml",
        "agents=dummy,other",
        "parallel_tasks.task_names=[navigate_to_messenger]",
        "parallel_tasks.app_variations=[[]]",
        f"hydra.searchpath=[file://{catalogs}]",
        f"logs_dir={catalogs}/logs",
    ])
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
        jobs = create_job_configs(config, overrides, "config_parallel_tasks")
    assert [(job.task_config_name, job.agent_config_name) for job in jobs] == [
        ("original_tasks", "dummy"), ("original_tasks", "other")
    ]


def test_hydra_searchpath_override_reaches_child_composition(catalogs, monkeypatch):
    overrides = normalize_cli_args([
        "tasks=sweep_a.yaml,sweep_b.yaml",
        "agents=dummy,other",
        f"logs_dir={catalogs}/logs",
        "parallel_tasks.task_names=[shared]",
        "parallel_tasks.app_variations=[[]]",
    ])
    searchpath = f"hydra.searchpath=[file://{catalogs}]"
    hydra_config = OmegaConf.create({
        "overrides": {"task": overrides, "hydra": [searchpath]},
        "job": {"config_name": "config_parallel_tasks"},
    })
    monkeypatch.setattr(parallel_launcher.HydraConfig, "get", lambda: hydra_config)
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=[*overrides, searchpath])
        jobs = create_job_configs(config)
    assert len(jobs) == 4


def test_unknown_task_fails_before_launch(catalogs):
    with pytest.raises(ValueError, match="Unknown task names"):
        compose_jobs(catalogs, "parallel_tasks.task_names=[missing]")


@pytest.mark.parametrize("selection", ["tasks=sweep_a,missing", "agents=dummy,missing"])
def test_unknown_config_fails_before_launch(catalogs, selection):
    with pytest.raises(Exception, match="missing"):
        compose_jobs(catalogs, selection)


def test_existing_overrides_and_native_multirun_are_preserved():
    arguments = ["tasks=original_tasks", "agent=dummy", "device=phone"]
    assert normalize_cli_args(arguments) == arguments


def test_existing_script_accepts_comma_selectors(catalogs):
    script = Path(__file__).resolve().parents[1] / "launch_parallel_agents.py"
    result = subprocess.run(
        [
            sys.executable,
            str(script),
            "tasks=sweep_a.yaml,sweep_b.yaml",
            "agents=dummy,other",
            f"hydra.searchpath=[file://{catalogs}]",
            "--cfg",
            "job",
        ],
        cwd=catalogs,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    )
    config = OmegaConf.create(result.stdout)
    assert list(config.parallel_tasks.task_configs) == ["sweep_a", "sweep_b"]
    assert list(config.parallel_tasks.agent_configs) == ["dummy", "other"]
    assert config.parallel_tasks.task_names == "all"
    arguments = ["--multirun", "tasks=original_tasks,user_goal_variations", "agent=dummy"]
    assert normalize_cli_args(arguments) == arguments


@pytest.mark.parametrize(
    "arguments",
    [["agents=dummy", "agent=other"], ["-m", "agents=dummy,other"], ["agents=[]"]],
)
def test_conflicting_or_empty_selectors_are_rejected(arguments):
    with pytest.raises(ValueError):
        normalize_cli_args(arguments)


def test_large_job_port_falls_back_to_valid_port():
    launcher = object.__new__(OpenAppsLauncher)
    port = launcher.pick_empty_port(start_port=5001 + 606 * 100)
    assert 0 < port <= 65535


def test_large_job_reuses_the_forwarded_port_in_the_app_process(tmp_path, monkeypatch):
    config = OmegaConf.create({
        "seed": 233,
        "job_id": 606,
        "logs_dir": str(tmp_path),
        "databases_dir": str(tmp_path / "databases"),
        "use_wandb": False,
    })
    parent = OpenAppsLauncher(config)
    saved = OmegaConf.load(parent.config_path)
    assert "web_app_port" not in saved
    forwarded = OmegaConf.merge(saved, {"web_app_port": parent.web_app_port})

    def unexpected_port_pick(*args, **kwargs):
        pytest.fail("The app subprocess must reuse its parent's forwarded port")

    monkeypatch.setattr(OpenAppsLauncher, "pick_empty_port", unexpected_port_pick)
    child = OpenAppsLauncher(forwarded)
    assert child.web_app_port == parent.web_app_port == forwarded.web_app_port
    assert child.web_app_url == parent.web_app_url


def test_worker_environment_interpolations_stay_lazy(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAPPS_WORKER_ONLY_TOKEN", raising=False)
    config = OmegaConf.create({"cluster": "slurm", "logs_dir": str(tmp_path)})
    job = OmegaConf.create({
        "job_id": 0,
        "task_name": "task",
        "app_overrides": [],
        "agent": {
            "model_pretty_name": "demo",
            "api_key": "${oc.env:OPENAPPS_WORKER_ONLY_TOKEN}",
        },
    })
    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda _: [job])
    monkeypatch.setattr(parallel_launcher, "run_via_slurm", lambda *args: args[1])
    assert parallel_launcher.launch_parallel(config) == [job]
    assert OmegaConf.is_interpolation(job.agent, "api_key")


@pytest.mark.parametrize("reference", ["${job_id}", "${agent.model_name}"])
@pytest.mark.parametrize("cluster", ["local", "slurm"])
def test_job_specific_logs_root_warns_before_parent_resolution(
    tmp_path, monkeypatch, reference, cluster
):
    config = OmegaConf.create({
        "cluster": cluster,
        "logs_dir": f"{tmp_path}/{reference}",
        "job_id": 0,
        "agent": {"model_name": "dummy"},
    })
    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda _: [])
    monkeypatch.setattr(parallel_launcher, "run_locally", lambda *args: None)
    monkeypatch.setattr(parallel_launcher, "run_via_slurm", lambda *args: [])
    with pytest.warns(UserWarning, match="logs_dir is resolved once in the parent"):
        parallel_launcher.launch_parallel(config)
    expected_parent = "0" if reference == "${job_id}" else "dummy"
    assert Path(config.logs_dir).parent == tmp_path / expected_parent


@pytest.mark.parametrize("cluster", ["local", "slurm"])
def test_sweep_level_logs_root_does_not_warn(tmp_path, monkeypatch, cluster):
    config = OmegaConf.create({
        "cluster": cluster,
        "logs_dir": f"{tmp_path}/${{project}}",
        "project": "open_apps",
    })
    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda _: [])
    monkeypatch.setattr(parallel_launcher, "run_locally", lambda *args: None)
    monkeypatch.setattr(parallel_launcher, "run_via_slurm", lambda *args: [])
    with warnings.catch_warnings(record=True) as captured:
        warnings.simplefilter("always")
        parallel_launcher.launch_parallel(config)
    assert not captured


@pytest.mark.parametrize("cluster", ["local", "slurm"])
def test_independent_launches_with_shared_logs_root_get_unique_storage(
    tmp_path, monkeypatch, cluster
):
    directories = []

    def create_jobs(config):
        return [OmegaConf.create({
            "job_id": 0,
            "task_name": "task",
            "app_overrides": [],
            "agent": {"model_pretty_name": "dummy"},
            "logs_dir": f"{config.logs_dir}/0",
            "databases_dir": f"{config.logs_dir}/0/databases",
        })]

    def record_local(config, jobs, *args):
        directories.append((jobs[0].logs_dir, jobs[0].databases_dir, None))

    def record_slurm(config, jobs, count, sweep_dir, *args):
        directories.append((jobs[0].logs_dir, jobs[0].databases_dir, str(sweep_dir)))
        return []

    monkeypatch.setattr(parallel_launcher, "create_job_configs", create_jobs)
    monkeypatch.setattr(parallel_launcher, "run_locally", record_local)
    monkeypatch.setattr(parallel_launcher, "run_via_slurm", record_slurm)
    for launch_index in range(2):
        config = OmegaConf.create({"cluster": cluster, "logs_dir": str(tmp_path)})
        parallel_launcher.launch_parallel(config)
    assert directories[0][0] != directories[1][0]
    assert directories[0][1] != directories[1][1]
    for logs_dir, databases_dir, slurm_dir in directories:
        run_dir = Path(logs_dir).parent
        assert run_dir.parent == tmp_path and run_dir.is_dir()
        assert run_dir.name.startswith("run-")
        assert run_dir.stat().st_mode & 0o777 == 0o755
        assert Path(databases_dir) == Path(logs_dir) / "databases"
        if cluster == "slurm":
            assert slurm_dir == str(run_dir / "slurm")


def test_slurm_receives_isolated_configs_and_launcher(catalogs, monkeypatch):
    config, jobs = compose_jobs(catalogs)
    submissions = []

    class Executor:
        def __init__(self, **kwargs):
            assert kwargs["cluster"] == "slurm"

        def update_parameters(self, **parameters):
            pass

        @contextmanager
        def batch(self):
            yield

        def submit(self, function, job_config, launcher_class):
            submissions.append((function, job_config, launcher_class))
            return type("Job", (), {"job_id": str(len(submissions))})()

    monkeypatch.setattr(parallel_launcher.submitit, "AutoExecutor", Executor)
    submitted = parallel_launcher.run_via_slurm(
        config, jobs, len(jobs), catalogs / "slurm", OpenAppsLauncher
    )
    assert len(submitted) == 16
    assert all(function is parallel_launcher.run_task for function, _, _ in submissions)
    assert all(launcher is OpenAppsLauncher for _, _, launcher in submissions)
    assert len({job.databases_dir for _, job, _ in submissions}) == 16


def test_local_uses_the_supplied_launcher(catalogs, monkeypatch):
    config, jobs = compose_jobs(catalogs, "parallel_tasks.task_names=[shared]")
    calls = []
    monkeypatch.setattr(
        parallel_launcher, "run_task", lambda job, launcher: calls.append((job, launcher))
    )
    parallel_launcher.run_locally(config, jobs, len(jobs), OpenAppsLauncher)
    assert calls == [(job, OpenAppsLauncher) for job in jobs]


def test_sweep_command_is_the_typed_line_with_secrets_hidden():
    command = parallel_launcher.sweep_command(
        ["agents=a,b", "themes=dark,default", "agent.api_key=sk-1", "agent.max_tokens=1024",
         "parallel_tasks.app_variations=[[apps/theme=dark]]"]
    )  # fmt: skip
    assert command == (
        "uv run launch_parallel_agents.py agents=a,b themes=dark,default "
        "agent.api_key=REDACTED agent.max_tokens=1024 "
        "'parallel_tasks.app_variations=[[apps/theme=dark]]'"
    )


def test_every_job_records_the_sweep_command(catalogs, monkeypatch, tmp_path):
    config, jobs = compose_jobs(catalogs, "parallel_tasks.task_names=[shared]")
    ran = []
    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda _config: jobs)
    monkeypatch.setattr(parallel_launcher, "run_locally", lambda _c, js, *_: ran.extend(js))
    config.cluster, config.logs_dir, config.open_leaderboard = "local", str(tmp_path), False
    # As CI runs it (`uv run -m pytest`): argv[0] is pytest's __main__.py.
    monkeypatch.setattr(parallel_launcher.sys, "argv", ["/x/pytest/__main__.py"])
    parallel_launcher.launch_parallel(config, arguments=["agents=dummy", "themes=dark"])
    assert ran and {job.sweep_command for job in ran} == {
        "uv run launch_parallel_agents.py agents=dummy themes=dark"
    }


def test_themes_selector_makes_one_variation_per_theme():
    arguments = normalize_cli_args(["agent=dummy", "themes=dark,mono"])
    assert 'parallel_tasks.app_variations=[["apps/theme=dark"], ["apps/theme=mono"]]' in arguments
    assert not any(a.startswith("themes=") for a in arguments)
    with pytest.raises(ValueError, match="themes= or parallel_tasks.app_variations="):
        normalize_cli_args(["themes=dark", "parallel_tasks.app_variations=[[a]]"])


def test_repeats_multiply_every_job_with_the_seed_fixed(catalogs):
    _, jobs = compose_jobs(catalogs, "parallel_tasks.repeats=2")
    assert len(jobs) == 32
    assert len({job.logs_dir for job in jobs}) == 32
    assert [job.repeat for job in jobs[:4]] == [0, 1, 0, 1]
    assert {job.seed for job in jobs} == {jobs[0].seed}
    # A repeat is the same job again: only its id and storage differ.
    first, again = jobs[0], jobs[1]
    assert (first.task_name, first.agent_config_name, list(first.app_overrides)) == (
        again.task_name, again.agent_config_name, list(again.app_overrides)
    )


def test_repeats_apply_to_the_single_file_sweep_too(tmp_path):
    overrides = [
        f"logs_dir={tmp_path}/logs",
        "parallel_tasks.task_names=[navigate_to_todo]",
        "parallel_tasks.app_variations=[[]]",
        "parallel_tasks.repeats=3",
    ]
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(config_name="config_parallel_tasks", overrides=overrides)
        jobs = create_job_configs(config, overrides, "config_parallel_tasks")
    assert [job.repeat for job in jobs] == [0, 1, 2]


def test_a_single_run_has_no_repeat_number(catalogs):
    _, jobs = compose_jobs(catalogs)
    assert {job.repeat for job in jobs} == {None}


def test_repeats_must_be_positive(catalogs):
    with pytest.raises(Exception, match="repeats must be at least 1"):
        compose_jobs(catalogs, "parallel_tasks.repeats=0")


def test_wandb_runs_share_the_sweep_group_and_are_typed_by_agent(catalogs):
    _, jobs = compose_jobs(catalogs)
    assert parallel_launcher.label_wandb_runs(jobs, "run-abc") == "run-abc"
    assert {job.wandb.group for job in jobs} == {"run-abc"}
    assert {job.wandb.job_type for job in jobs} == {"dummy", "other"}


def test_wandb_labels_set_on_the_command_line_are_kept(catalogs):
    _, jobs = compose_jobs(catalogs, "wandb.group=mine", "wandb.job_type=baseline")
    assert parallel_launcher.label_wandb_runs(jobs, "run-abc") == "mine"
    assert {(job.wandb.group, job.wandb.job_type) for job in jobs} == {("mine", "baseline")}


def test_auto_hostname_points_each_model_at_the_node_serving_it():
    jobs = [
        OmegaConf.create({"agent": {"hostname": "auto", "model_name": "org/a", "port": "8000"}}),
        OmegaConf.create({"agent": {"hostname": "auto", "model_name": "org/a", "port": "8000"}}),
        OmegaConf.create({"agent": {"hostname": "auto", "model_name": "org/b", "port": "9000"}}),
        OmegaConf.create({"agent": {"hostname": "pinned", "model_name": "org/c"}}),
    ]
    looked_up = []

    def find(model, port, api_key):
        looked_up.append((model, port))
        return {"org/a": ("node-1", "8000"), "org/b": ("node-2", "8003")}[model]

    found = parallel_launcher.resolve_auto_hostnames(jobs, find=find)
    assert [j.agent.hostname for j in jobs] == ["node-1", "node-1", "node-2", "pinned"]
    assert [j.agent.get("port") for j in jobs] == ["8000", "8000", "8003", None]
    assert looked_up == [("org/a", "8000"), ("org/b", "9000")]  # once per model and port
    assert found == {("org/a", "8000"): ("node-1", "8000"), ("org/b", "9000"): ("node-2", "8003")}


def test_auto_hostname_skips_hosted_agents_in_a_mixed_sweep():
    jobs = [
        OmegaConf.create({"agent": {"hostname": "auto", "model_name": "org/a", "client_type": "vllm"}}),
        OmegaConf.create({"agent": {"hostname": "auto", "model_name": "gpt", "client_type": "openai"}}),
    ]
    found = parallel_launcher.resolve_auto_hostnames(jobs, find=lambda *_: ("node-1", "8000"))
    assert found == {("org/a", "8000"): ("node-1", "8000")}
    assert [j.agent.hostname for j in jobs] == ["node-1", "auto"]


def test_find_vllm_host_picks_the_node_serving_the_model_and_says_when_none_does():
    serving = {("gpu-2", "8000"): "org/a", ("gpu-1", "8004"): "org/b"}
    probe = lambda node, port, model, key: serving.get((node, port)) == model  # noqa: E731
    nodes = ["gpu-1", "gpu-2"]
    assert parallel_launcher.find_vllm_host("org/a", nodes=nodes, probe=probe) == ("gpu-2", "8000")
    # Several servers on one node: each on its own port in AUTO_PORTS.
    assert parallel_launcher.find_vllm_host("org/b", nodes=nodes, probe=probe) == ("gpu-1", "8004")
    with pytest.raises(RuntimeError, match="none of your running jobs"):
        parallel_launcher.find_vllm_host("org/z", nodes=["gpu-1", "gpu-2"], probe=probe)


def test_serves_model_reads_the_vllm_model_list():
    import http.server
    import threading

    class Models(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            body = json.dumps({"data": [{"id": "org/a"}]}).encode()
            self.send_response(200 if self.path == "/v1/models" else 404)
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Models)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        port = server.server_port
        assert parallel_launcher.serves_model("127.0.0.1", port, "org/a")
        assert not parallel_launcher.serves_model("127.0.0.1", port, "org/other")
    finally:
        server.shutdown()
    assert not parallel_launcher.serves_model("127.0.0.1", port, "org/a", timeout=1)  # gone


def test_serve_composes_and_is_local_only(monkeypatch, tmp_path):
    with initialize_config_dir(config_dir=str(config_dir()), version_base=None):
        config = compose(
            config_name="config_parallel_tasks",
            overrides=["serve=vllm", f"logs_dir={tmp_path}/logs"],
        )
    assert config.serve.name == "vllm"
    assert config.serve.extra_args == ["--trust-remote-code"]
    monkeypatch.chdir(tmp_path)
    config.cluster = "slurm"
    with pytest.raises(ValueError, match="serve=vllm starts the server beside local jobs"):
        parallel_launcher.launch_parallel(config)


FAKE_VLLM = '''
import http.server, json, sys
args = sys.argv[1:]
model, port = args[1], int(args[args.index("--port") + 1])
print("fake vllm", " ".join(args), flush=True)
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"data": [{"id": model}]}).encode()
        self.send_response(200); self.end_headers(); self.wfile.write(body)
    def log_message(self, *a): pass
http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
'''


def test_serve_starts_vllm_points_the_jobs_at_it_and_stops_it(tmp_path, capsys):
    from open_apps import serve as S

    script = tmp_path / "fake_vllm.py"
    script.write_text(FAKE_VLLM)
    serve = OmegaConf.create({
        "command": f"{sys.executable} {script}", "port": None, "tensor_parallel_size": 2,
        "extra_args": ["--trust-remote-code"], "startup_timeout": 30, "poll_interval": 0.2,
    })  # fmt: skip
    config = OmegaConf.create({"serve": serve, "logs_dir": str(tmp_path)})
    agent = {"client_type": "vllm", "model_name": "org/M", "hostname": None, "port": "8000"}
    jobs = [OmegaConf.create({"agent": agent}), OmegaConf.create({"agent": agent})]
    with parallel_launcher.served(config, jobs) as server:
        assert S.lists_model(server.port, "AMI_RULZ", "org/M")
        assert {(j.agent.hostname, j.agent.port) for j in jobs} == {("127.0.0.1", str(server.port))}
        server.check()
        process = server.process
    assert process.poll() is not None  # stopped with the sweep
    log = (tmp_path / "vllm.log").read_text()
    assert "serve org/M --host 127.0.0.1" in log and "--tensor-parallel-size 2" in log
    assert "--api-key AMI_RULZ" in log
    printed = capsys.readouterr().out
    assert "--trust-remote-code --api-key ***\n" in printed and "AMI_RULZ" not in printed


def test_serve_refuses_two_checkpoints_and_skips_hosted_agents():
    from open_apps import serve as S

    def job(client, model):
        return OmegaConf.create({"agent": {"client_type": client, "model_name": model}})

    with pytest.raises(S.ServeError, match="serves one model"):
        S.served_model([job("vllm", "a"), job("vllm", "b")])
    assert S.served_model([job("openai", "gpt"), job("dummy", "dummy")]) is None
    assert S.served_model([job("vllm", "a"), job("openai", "gpt")]) == "a"
