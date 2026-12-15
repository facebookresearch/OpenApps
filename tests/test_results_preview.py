"""The local results preview (open_apps.results_preview) over tiny synthetic runs.

Each fixture run is laid out the way the launcher writes one: a job dir with
the saved ``config.yaml`` and, inside it, BrowserGym's experiment dir with
``summary_info.json``.
"""

from __future__ import annotations

import io
import json
import subprocess
import sys
import threading
import urllib.request
from pathlib import Path

import pytest
import yaml

from open_apps.results_preview import cli, document as D, page as P, progress, reproduce, runs as R
from open_apps.results_preview.halftone import TILE, tile


def make_run(
    job_dir: Path,
    *,
    agent: str = "Model-A",
    task: str = "todo_add",
    reward: float = 1.0,
    err: str | None = None,
    steps: int = 5,
    overrides: list[str] | None = None,
    seed: int = 233,
    started: str = "2025-01-01_19-42-15",
    max_steps: int = 30,
    agent_extra: dict | None = None,
    extra: dict | None = None,
    summary_extra: dict | None = None,
) -> Path:
    job_dir.mkdir(parents=True, exist_ok=True)
    config = {
        "project": "open_apps",
        # Big unrelated blocks, as in a real config, that must not matter.
        "apps": {"todo": {"title": "x", "items": [{"a": 1}, {"b": 2}]}},
        "agent": {"_target_": "x.AgentArgs", "model_name": f"org/{agent}",
                  "model_pretty_name": agent, "prompt": "line one\nline: two\n",
                  **(agent_extra or {})},
        "tasks": {task: {"goal": "do it"}},
        "browsergym_env_args": {"task_seed": 42, "max_steps": max_steps},
        "task_name": task,
        "seed": seed,
        "app_overrides": overrides or [],
        **(extra or {}),
    }  # fmt: skip
    (job_dir / "config.yaml").write_text(yaml.safe_dump(config, sort_keys=False))
    exp = job_dir / f"{started}_AgentArgs_on_{abs(hash((task, started))):x}_42"
    exp.mkdir()
    summary = {"n_steps": steps, "cum_reward": reward, "err_msg": err,
               "stack_trace": f"Traceback\n{err}" if err else None,
               "stats.cum_steps": steps + 1, **(summary_extra or {})}  # fmt: skip
    (exp / "summary_info.json").write_text(json.dumps(summary))
    return exp


@pytest.fixture
def logs(tmp_path) -> Path:
    """Two models; A on three tasks (one errored run), B on one task, nested
    at different depths."""
    root = tmp_path / "logs"
    sweep = root / "2025-01-01_19-00-00-me" / "run-abc"
    make_run(sweep / "0", task="todo_add", reward=1.0, steps=4)
    make_run(sweep / "1", task="todo_toggle", reward=0.0, steps=10)
    make_run(sweep / "2", task="calendar_add", reward=1.0, steps=6,
             overrides=["apps/theme=dark"])  # fmt: skip
    make_run(sweep / "3", task="calendar_add", err="webapp did not start", reward=0)
    make_run(root / "deeper" / "a" / "b" / "single", agent="Model-B", task="todo_add",
             reward=0.0, steps=8)  # fmt: skip
    return root


def test_one_row_per_model_from_nested_runs(logs):
    results = R.collect([logs])
    assert [r.label for r in results.rows] == ["Model-A", "Model-B"]
    a, b = results.rows
    assert (a.rank, a.episodes, a.successes, a.errored, a.tasks) == (1, 3, 2, 1, 3)
    assert a.mean_steps == pytest.approx((4 + 10 + 6) / 3)
    assert (b.episodes, b.successes, b.tasks) == (1, 0, 1)
    assert {t.label for t in a.by_task} == {"todo_add", "todo_toggle", "calendar_add"}
    assert {v.label for v in a.by_variation} == {"default", "apps/theme=dark"}
    assert results.n_episodes == 4 and results.n_errored == 1


def test_steps_are_split_by_outcome(logs):
    a = R.collect([logs]).rows[0]
    # todo_add (4) and calendar_add (6) passed; todo_toggle failed at 10.
    assert a.mean_passed_steps == pytest.approx(5.0)
    assert a.mean_failed_steps == pytest.approx(10.0)
    toggle = next(t for t in a.by_task if t.label == "todo_toggle")
    assert (toggle.mean_passed_steps, toggle.mean_failed_steps) == (None, 10.0)
    (row, _) = rows_of(D.document(R.collect([logs])))
    t = row["details"]["totals"]
    assert (t["steps_mean_success"], t["steps_mean_failure"]) == (5.0, 10.0)
    apps = {b["value"]: b for b in row["details"]["breakdowns"]["app"]}
    assert (apps["other"]["steps_mean_success"], apps["other"]["steps_mean_failure"]) == (5.0, 10.0)
    js = (P.ASSETS / "leaderboard.js").read_text()
    assert 'label: "Steps ✓"' in js and 'label: "Steps ✗"' in js and '"Avg steps"' not in js


def _tokens(i: int, o: int) -> dict:
    return {"stats.cum_input_tokens": i, "stats.cum_output_tokens": o}


def test_tokens_are_read_from_the_summary_and_averaged(tmp_path):
    make_run(tmp_path / "0", task="a", summary_extra=_tokens(9_000, 1_000))
    make_run(tmp_path / "1", task="b", summary_extra=_tokens(25_000, 5_000))
    make_run(tmp_path / "2", task="c")  # from before the agent reported usage
    results = R.collect([tmp_path])
    (row,) = results.rows
    assert sorted(r.tokens or 0 for r in results.runs) == [0, 10_000, 30_000]
    assert row.mean_tokens == pytest.approx(20_000)
    doc = D.document(results)
    assert doc["tokens"] is True  # the Tokens column starts shown
    (r,) = rows_of(doc)
    t = r["details"]["totals"]
    assert (t["tokens"], t["tokens_mean"], t["tokens_reported"]) == (40_000, 20_000, 2)
    assert sorted(e["tokens"] or 0 for e in r["details"]["episodes"]) == [0, 10_000, 30_000]
    assert "20,000 tokens" in cli.summary(results)


def test_episode_tokens_ignore_missing_and_bad_values():
    assert R.episode_tokens({}) is None
    assert R.episode_tokens(_tokens(10, 5)) == 15
    assert R.episode_tokens({"stats.cum_input_tokens": 7}) == 7
    assert R.episode_tokens({"stats.cum_input_tokens": float("nan")}) is None
    assert R.episode_tokens({"stats.cum_input_tokens": -1, "stats.cum_output_tokens": "x"}) is None


def test_success_rate_and_wilson_interval(logs):
    a = R.collect([logs]).rows[0]
    assert a.rate == pytest.approx(2 / 3)
    lo, hi = a.ci
    # Wilson 95% for 2/3: the textbook values.
    assert lo == pytest.approx(0.2077, abs=1e-3)
    assert hi == pytest.approx(0.9385, abs=1e-3)
    assert R.wilson(0, 0) is None
    assert R.wilson(0, 10)[0] == 0.0
    assert R.wilson(10, 10)[1] == pytest.approx(1.0)


def test_errored_runs_are_excluded_and_counted(tmp_path):
    root = tmp_path / "logs"
    make_run(root / "0", task="t1", reward=1.0)
    make_run(root / "1", task="t2", err="Timeout talking to vLLM", reward=0)
    row = R.collect([root]).rows[0]
    assert (row.episodes, row.successes, row.errored, row.rate) == (1, 1, 1, 1.0)
    assert row.tasks == 1  # t2 never ran to completion
    assert row.errors[0][0] == "t2" and "Timeout" in row.errors[0][2]
    # Only errored runs: listed, but without a rate, and ranked last.
    make_run(root / "2", agent="Broken", task="t1", err="boom", reward=0)
    rows = R.collect([root]).rows
    assert rows[-1].label == "Broken" and rows[-1].rate is None


def test_reruns_count_once(tmp_path):
    first, rerun = tmp_path / "sweep", tmp_path / "sweep-r2"
    # Same cell three ways: an errored re-run never beats a clean run ...
    make_run(first / "0", task="t", reward=0.0, started="2025-01-01_10-00-00")
    make_run(rerun / "0", task="t", err="crash", reward=0, started="2025-01-02_10-00-00")
    # ... a later clean run beats an earlier one ...
    make_run(first / "1", task="u", reward=0.0, started="2025-01-01_10-00-00")
    make_run(rerun / "1", task="u", reward=1.0, started="2025-01-02_10-00-00")
    # ... and a clean re-run beats an errored original.
    make_run(first / "2", task="v", err="crash", reward=0, started="2025-01-01_10-00-00")
    make_run(rerun / "2", task="v", reward=1.0, started="2024-12-31_10-00-00")
    # A different variation or seed is a different cell.
    make_run(first / "3", task="t", reward=1.0, overrides=["apps/theme=dark"])
    make_run(first / "4", task="t", reward=1.0, seed=7)
    results = R.collect([first, rerun])
    row = results.rows[0]
    assert results.duplicates == 3 and row.replaced == 3
    assert (row.episodes, row.successes, row.errored) == (5, 4, 0)
    picked = {(r.task, r.variation, r.seed): r for r in results.runs}
    assert picked[("t", "default", "233")].success is False
    assert picked[("u", "default", "233")].success is True
    assert picked[("v", "default", "233")].errored is False


def test_filters_by_agent_and_task_globs(logs):
    rows = R.collect([logs], agents=["Model-B"]).rows
    assert [r.label for r in rows] == ["Model-B"]
    rows = R.collect([logs], tasks=["todo_*"]).rows
    assert {t.label for r in rows for t in r.by_task} == {"todo_add", "todo_toggle"}
    rows = R.collect([logs], agents=["Model-*"], tasks=["calendar_*"]).rows
    assert [(r.label, r.episodes, r.errored) for r in rows] == [("Model-A", 1, 1)]
    assert R.collect([logs], agents=["nope"]).rows == []


def test_config_parsing_reads_only_the_identifying_keys(tmp_path):
    text = (
        "project: open_apps\napps:\n  todo:\n    task_name: not this one\n"
        "agent:\n  model_name: org/M\n  prompt: 'a: b'\n"
        "task_name: real\napp_overrides:\n- apps/theme=dark\n- apps/todo/content=long\n"
        "seed: 3\n"
    )
    path = tmp_path / "config.yaml"
    path.write_text(text)
    config = R.read_config(path)
    assert config["task_name"] == "real" and "apps" not in config
    assert R.agent_name(config) == "org/M"  # no pretty name: the raw model name
    assert R.variation_label(config["app_overrides"]) == (
        "apps/theme=dark, apps/todo/content=long"
    )


def test_runs_without_a_config_and_unfinished_runs_are_reported(tmp_path):
    exp = tmp_path / "orphan" / "2025-01-01_00-00-00_AgentArgs_on_x_42"
    exp.mkdir(parents=True)
    (exp / "summary_info.json").write_text(json.dumps({"cum_reward": 1.0}))
    running = tmp_path / "job" / "2025-01-01_19-42-15_AgentArgs_on_y_42"
    running.mkdir(parents=True)
    (running / "exp_args.pkl").write_bytes(b"")
    found = R.find_runs([tmp_path])
    assert found.runs == []
    assert [why for _, why in found.skipped] == ["no config.yaml beside it"]
    assert found.unfinished == [str(running.resolve())]


def page_doc(html: str) -> dict:
    """The JSON document a rendered page hands its element (a data: URL)."""
    import base64
    import re

    url = re.search(r'<openapps-leaderboard\s+src="data:application/json;base64,([^"]+)"', html)
    return json.loads(base64.b64decode(url.group(1)))


def rows_of(doc: dict) -> list[dict]:
    (tab,) = doc["suites"].values()
    return tab["rows"]


def test_the_page_lists_the_sweep_commands_under_the_models(tmp_path):
    first = "uv run launch_parallel_agents.py agents=Model-A,Model-B themes=dark"
    make_run(tmp_path / "s1" / "0", agent="Model-A", started="2025-01-01_10-00-00",
             extra={"sweep_command": first})
    make_run(tmp_path / "s1" / "1", agent="Model-B", started="2025-01-01_10-00-01",
             extra={"sweep_command": first})
    make_run(tmp_path / "s2" / "0", agent="Model-C", started="2025-01-02_10-00-00",
             extra={"sweep_command": "uv run launch_parallel_agents.py agent=Model-C"})
    make_run(tmp_path / "old" / "0", agent="Model-D", started="2024-12-31_10-00-00")  # none
    doc = page_doc(P.Page(R.collect([tmp_path]), background_seed=0).html())
    (tab,) = doc["suites"].values()
    assert tab["commands"] == [
        {"text": first, "label": "2 runs · Model-A, Model-B"},
        {"text": "uv run launch_parallel_agents.py agent=Model-C", "label": "1 run · Model-C"},
    ]  # fmt: skip


def make_episode(
    job_dir: Path,
    *,
    agent: str = "Qwen-X",
    task: str = "todo_add",
    reward: float | None = 1.0,
    reason: str = "claim",
    err: str | None = None,
    steps: int = 3,
    variation: list[str] | None = None,
    started: str = "2025-01-01_19-42-15",
    tokens: tuple[int, int] | None = (100, 10),
    extra: dict | None = None,
) -> Path:
    """An experiment dir holding only the launcher's episode.json, as copied
    off a cluster: no summary_info.json, no config.yaml."""
    exp = job_dir / f"{started}_AgentArgs_on_{abs(hash((task, started))):x}_42"
    exp.mkdir(parents=True)
    step = {"tokens_in": tokens[0], "tokens_out": tokens[1]} if tokens else {}
    record = {
        "record_version": 1,
        "identity": {"task_name": task, "agent_name": agent, "seed": 233,
                     "task_seed": 42, "variation": variation or []},
        # App states the preview must not need (or re-score).
        "initial_state": {"todo": [{"id": 0}]}, "final_state": {"todo": []},
        "termination": {"reason": reason, "final_action": None, "err_msg": err},
        "steps": [{"step": i, **step} for i in range(steps)],
        "n_steps": steps,
        **({"cum_reward": reward} if reward is not None else {}),
        **(extra or {}),
    }  # fmt: skip
    (exp / "episode.json").write_text(json.dumps(record))
    return exp


def test_episode_json_is_read_when_there_is_no_summary_and_config(tmp_path):
    sweep = tmp_path / "2025-01-01-sweep"
    make_episode(sweep / "0", task="a", reward=1.0, tokens=(900, 100))
    make_episode(sweep / "1", task="b", reward=0.0, reason="max_steps", steps=30,
                 variation=["apps/theme=dark"], tokens=(2_000, 1_000))  # fmt: skip
    make_episode(sweep / "2", task="c", reward=0.0, reason="error", err="Traceback\nboom")
    found = R.find_runs([tmp_path])
    assert found.skipped == [] and found.unfinished == []
    runs = {r.task: r for r in found.runs}
    assert runs["a"].agent == "Qwen-X" and runs["a"].success and runs["a"].tokens == 3_000
    assert runs["a"].seed == "233" and runs["a"].variation == "default"
    assert runs["a"].setup is None and runs["a"].source == str(sweep.resolve())
    b = runs["b"]
    assert (b.success, b.n_steps, b.variation) == (False, 30, "apps/theme=dark")
    assert b.overrides == ("apps/theme=dark",) and b.tokens == 90_000
    assert runs["c"].errored and runs["c"].error == "boom"
    (row,) = R.collect([tmp_path]).rows
    assert (row.label, row.episodes, row.successes, row.errored) == ("Qwen-X", 2, 1, 1)
    doc = page_doc(P.Page(R.collect([tmp_path]), background_seed=0).html())
    assert [r["agent"] for r in rows_of(doc)] == ["Qwen-X"]


def test_episode_json_without_cum_reward_uses_its_task_success_score(tmp_path):
    make_episode(tmp_path / "0", task="a", reward=None, extra={"scores": {"task_success": True}})
    make_episode(tmp_path / "1", task="b", reward=None, extra={"scores": None})
    runs = {r.task: r.success for r in R.find_runs([tmp_path]).runs}
    assert runs == {"a": True, "b": False}


def test_summary_and_config_win_over_episode_json(tmp_path):
    exp = make_run(tmp_path / "0", agent="From-Config", reward=1.0)
    (exp / "episode.json").write_text(json.dumps(
        {"identity": {"agent_name": "From-Episode", "task_name": "x"}, "cum_reward": 0.0}
    ))  # fmt: skip
    (run,) = R.find_runs([tmp_path]).runs
    assert (run.agent, run.success) == ("From-Config", True)
    assert run.setup is not None  # the launcher config's Reproduce section


def test_an_orphan_summary_falls_back_to_its_episode_json(tmp_path):
    exp = make_episode(tmp_path / "copied", task="a", reward=1.0)
    (exp / "summary_info.json").write_text(json.dumps({"cum_reward": 0.0}))
    found = R.find_runs([tmp_path])
    assert found.skipped == [] and [(r.task, r.success) for r in found.runs] == [("a", True)]


def test_episode_filters_and_unreadable_episodes(tmp_path):
    make_episode(tmp_path / "0", agent="Qwen-X", task="todo_add")
    make_episode(tmp_path / "1", agent="Gemma-Y", task="todo_add")
    make_episode(tmp_path / "2", agent="Qwen-X", task="calendar_add")
    bad = tmp_path / "3" / "2025-01-01_00-00-00_AgentArgs_on_z_42"
    bad.mkdir(parents=True)
    (bad / "episode.json").write_text(json.dumps({"no": "identity"}))
    found = R.find_runs([tmp_path], agents=["Qwen-*"], tasks=["todo_*"])
    assert [(r.agent, r.task) for r in found.runs] == [("Qwen-X", "todo_add")]
    assert [(Path(w).name, why) for w, why in found.skipped] == [
        ("episode.json", "unreadable: episode.json has no identity")
    ]


def test_out_writes_one_self_contained_html_file(logs, tmp_path, capsys):
    out = tmp_path / "page.html"
    assert cli.main([str(logs), "--out", str(out), "--background-seed", "1"]) == 0
    printed = capsys.readouterr().out
    assert "1. Model-A" in printed and "66.7%" in printed and f"wrote {out}" in printed
    html = out.read_text()
    assert html.startswith("<!doctype html>")
    rows = {r["agent"]: r for r in rows_of(page_doc(html))}
    assert set(rows) == {"Model-A", "Model-B"}
    a = rows["Model-A"]
    assert a["rank"] == 1 and a["details"]["totals"]["episodes"] == 3
    assert "todo_toggle" in {e["task"] for e in a["details"]["episodes"]}
    errors = [e["error"] for r in rows.values() for e in r["details"]["episodes"] if e["error"]]
    assert any("webapp did not start" in m for m in errors)  # the errored run's message
    # Nothing external: script, styles, data and texture are all data: URLs.
    for needle in ("http://", "https://", "<link"):
        assert needle not in html
    for kind in ("application/json", "text/css", "text/javascript", "image/png"):
        assert f"data:{kind};base64," in html
    assert "Save as HTML" not in html  # the save links are only on the served page


def test_a_label_cannot_inject_markup(tmp_path):
    make_run(tmp_path / "0", agent="<script>alert(1)</script>")
    html = P.Page(R.collect([tmp_path]), background_seed=0).html()
    # The data is base64 inside an attribute, and the element only ever sets
    # textContent, so a label never reaches the markup.
    assert "<script>alert(1)" not in html
    assert rows_of(page_doc(html))[0]["agent"] == "<script>alert(1)</script>"
    js = (P.ASSETS / "leaderboard.js").read_text()
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js


def test_no_runs_says_where_to_run_it(tmp_path, capsys):
    assert cli.main([str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "No finished runs under" in err and "where the logs are" in err
    assert "rsync -am --exclude='wandb/'" in err and "summary_info.json" in err


def test_ssh_hint_uses_openapps_ssh_host(monkeypatch):
    monkeypatch.setenv("OPENAPPS_SSH_HOST", "my-cluster")
    hint = P.how_to_view(8766)
    assert "ssh -N -L 8766:localhost:8766 my-cluster" in hint
    assert "OPENAPPS_SSH_HOST" not in hint
    monkeypatch.delenv("OPENAPPS_SSH_HOST")
    hint = P.how_to_view(8766)
    assert P.socket.gethostname() in hint and "set OPENAPPS_SSH_HOST" in hint


def test_serve_opens_a_browser_only_with_a_display(logs, monkeypatch, capsys):
    page = P.Page(R.collect([logs]), background_seed=0)
    opened = []
    monkeypatch.setattr(P.webbrowser, "open", lambda url: opened.append(url) or True)

    class Server:
        server_port = 8799

        def serve_forever(self):
            raise KeyboardInterrupt

        def server_close(self):
            pass

    monkeypatch.setattr(P, "make_server", lambda *a, **k: Server())
    monkeypatch.setenv("OPENAPPS_SSH_HOST", "my-cluster")
    monkeypatch.setattr(P, "has_display", lambda: False)
    P.serve(page)
    assert not opened
    assert "ssh -N -L 8799:localhost:8799 my-cluster" in capsys.readouterr().out
    monkeypatch.setattr(P, "has_display", lambda: True)
    P.serve(page)
    assert opened == ["http://localhost:8799/"]
    assert "ssh -N" not in capsys.readouterr().out


def test_the_server_serves_the_page_and_its_two_downloads(logs, monkeypatch):
    page = P.Page(R.collect([logs]), background_seed=0)
    monkeypatch.setattr(page, "pdf", lambda: b"%PDF-1.4 stub")
    server = P.make_server(page, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        index = opener.open(base + "/").read().decode()
        assert "Save as HTML" in index and "Save as PDF" in index
        saved = opener.open(base + "/results.html")
        assert "attachment" in saved.headers["Content-Disposition"]
        assert "Save as HTML" not in saved.read().decode()
        assert opener.open(base + "/results.pdf").read() == b"%PDF-1.4 stub"
        with pytest.raises(urllib.error.HTTPError):
            opener.open(base + "/etc/passwd")
    finally:
        server.shutdown()
        server.server_close()


def test_launch_never_raises_and_only_serves_from_a_terminal(logs, monkeypatch, capsys):
    served = []
    monkeypatch.setattr(cli, "serve", lambda page, **k: served.append(page))
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: False, raising=False)
    cli.launch([logs])
    assert not served
    assert f"uv run -m open_apps.results_preview {logs}" in capsys.readouterr().out
    monkeypatch.setattr(cli.sys.stdout, "isatty", lambda: True, raising=False)
    cli.launch([logs])
    assert len(served) == 1
    monkeypatch.setattr(cli, "collect", lambda *a, **k: 1 / 0)
    cli.launch([logs])  # does not raise
    assert "Results preview failed" in capsys.readouterr().err


def test_the_halftone_tile_is_seamless_faint_and_new_each_run():
    a = tile("light", seed=1)
    assert a.size == (TILE, TILE)
    assert tile("light", seed=1).tobytes() == a.tobytes()
    assert tile("light").tobytes() != tile("light").tobytes()
    lo, hi = min(a.getdata()), max(a.getdata())
    assert all(abs(x - y) < 40 for x, y in zip(lo, hi))  # faint


def test_runs_as_a_module(logs, tmp_path):
    out = tmp_path / "m.html"
    done = subprocess.run(
        [sys.executable, "-m", "open_apps.results_preview", str(logs), "--out", str(out)],
        capture_output=True, text=True, check=True,
    )  # fmt: skip
    assert "Model-A" in done.stdout and out.is_file()


def test_the_rsync_filter_keeps_exactly_what_discovery_reads(logs, tmp_path):
    """The docs' rsync line copies config.yaml and summary_info.json only; a
    copy made with it must give the same table."""
    if not Path("/usr/bin/rsync").exists() and not Path("/bin/rsync").exists():
        pytest.skip("rsync not installed")
    # Bulky files a real run has, which the filter must leave behind.
    for exp in logs.rglob("*_AgentArgs_on_*"):
        (exp / "step_0.pkl.gz").write_bytes(b"x" * 100)
        (exp / "screenshot_step_0.png").write_bytes(b"x")
        wandb = exp.parent / "wandb" / "run-1" / "files"
        wandb.mkdir(parents=True)
        (wandb / "config.yaml").write_text("wandb: copy\n")
    copy = tmp_path / "runs"
    filters = cli.RSYNC.split(" <cluster>")[0].split()[1:]
    subprocess.run(
        ["rsync", *[f.replace("'", "") for f in filters], f"{logs}/", f"{copy}/"],
        check=True,
    )
    copied = [p for p in copy.rglob("*") if p.is_file()]
    assert {p.name for p in copied} == {"config.yaml", "summary_info.json"}
    assert not any("wandb" in p.parts for p in copied)
    summary = lambda root: [(r.label, r.episodes, r.successes, r.errored)
                            for r in R.collect([root]).rows]  # fmt: skip  # noqa: E731
    assert summary(copy) == summary(logs)


@pytest.mark.parametrize("enabled", [True, False])
def test_a_local_sweep_opens_the_preview_unless_turned_off(tmp_path, monkeypatch, enabled):
    from omegaconf import OmegaConf

    from open_apps import parallel_launcher
    import open_apps.results_preview as preview

    opened = []
    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda config: [])
    monkeypatch.setattr(parallel_launcher, "run_locally", lambda *a: None)
    monkeypatch.setattr(preview, "launch", lambda paths: opened.append(paths))
    config = OmegaConf.create(
        {"cluster": "local", "logs_dir": str(tmp_path / "log_outputs" / "now-me"),
         "open_leaderboard": enabled}
    )  # fmt: skip
    parallel_launcher.launch_parallel(config)
    assert opened == ([[tmp_path / "log_outputs"]] if enabled else [])


def test_a_slurm_sweep_prints_the_preview_command(tmp_path, monkeypatch, capsys):
    from omegaconf import OmegaConf

    from open_apps import parallel_launcher

    monkeypatch.setattr(parallel_launcher, "create_job_configs", lambda config: [])
    monkeypatch.setattr(parallel_launcher, "run_via_slurm", lambda *a: [])
    config = OmegaConf.create(
        {"cluster": "slurm", "logs_dir": str(tmp_path / "logs" / "sweep")}
    )
    parallel_launcher.launch_parallel(config)
    out = capsys.readouterr().out
    assert f"uv run -m open_apps.results_preview {tmp_path / 'logs'}" in out
    config.open_leaderboard = False
    config.logs_dir = str(tmp_path / "logs" / "sweep")
    parallel_launcher.launch_parallel(config)
    assert "results_preview" not in capsys.readouterr().out


# --- the drill-down's Reproduce and Configuration sections ---------------------

AGENT_SETUP = {"client_type": "vllm", "use_screenshot": True, "use_axtree": False,
               "use_history": True, "temperature": None, "max_tokens": None,
               "hostname": "gpu-node-1"}  # fmt: skip
DARK = ["apps/theme=dark"]
GERMAN = ["apps/theme=default", "apps/todo/content=german"]


def sweep_runs(root: Path, tasks, variations, extra_agent=None, sweep_command=None,
               **kwargs) -> None:
    """One job per (variation, task), as launch_parallel_agents.py lays them out."""
    job = len(list(root.glob("*"))) if root.exists() else 0
    for variation in variations:
        for task in tasks:
            make_run(root / str(job), task=task, overrides=variation,
                     agent_extra={**AGENT_SETUP, **(extra_agent or {})},
                     extra={"agent_config_name": "my-agent", "device": {
                         "name": "desktop", "viewport": [1920, 1080]},
                         **({"sweep_command": sweep_command} if sweep_command else {})},
                     **kwargs)  # fmt: skip
            job += 1


def parse_command(text: str) -> dict:
    """The command's Hydra overrides, parsed the way the launcher parses them."""
    import shlex

    from hydra.core.override_parser.overrides_parser import OverridesParser

    args = shlex.split(text.replace("\\\n", " "))
    assert args[:3] == ["uv", "run", "launch_parallel_agents.py"]
    parser = OverridesParser.create()
    return {a.partition("=")[0]: parser.parse_override(a).value() for a in args[3:]}


def test_the_command_reruns_the_agent_tasks_variations_and_seed(tmp_path):
    sweep_runs(tmp_path, ["todo_add", "calendar_add"], [[], DARK, GERMAN], seed=7)
    (row,) = R.collect([tmp_path]).rows
    rep = reproduce.commands(row.runs)
    assert rep.n_configs == 1 and len(rep.commands) == 1
    text = rep.commands[0].text
    assert "agent=my-agent" in text and "seed=7" in text
    args = parse_command(text)
    # Round trip: the overrides parse back to the runs' tasks and variations.
    assert set(args["parallel_tasks.task_names"]) == {r.task for r in row.runs}
    assert {tuple(v) for v in args["parallel_tasks.app_variations"]} == {
        tuple(r.overrides) for r in row.runs
    }
    assert args["seed"] == 7 and args["browsergym_env_args.max_steps"] == 30
    assert args["device"] == "desktop"
    assert "agent.hostname" not in args  # a cluster node is no use to the reader


def test_runs_off_one_grid_get_one_command_per_block(tmp_path):
    sweep_runs(tmp_path, ["a_task", "b_task"], [[], DARK])
    sweep_runs(tmp_path, ["c_task"], [[]])
    (row,) = R.collect([tmp_path]).rows
    rep = reproduce.commands(row.runs)
    assert rep.n_configs == 1
    cells = set()
    for command in rep.commands:
        args = parse_command(command.text)
        for task in args["parallel_tasks.task_names"]:
            for variation in args["parallel_tasks.app_variations"]:
                cells.add((task, tuple(variation)))
    assert cells == {(r.task, tuple(r.overrides)) for r in row.runs}  # exactly


def test_mixed_configurations_yield_one_command_each(tmp_path):
    sweep_runs(tmp_path / "short", ["todo_add"], [[]], max_steps=15)
    sweep_runs(tmp_path / "long", ["todo_add"], [DARK], max_steps=30)
    (row,) = R.collect([tmp_path]).rows
    rep = reproduce.commands(row.runs)
    assert rep.n_configs == 2 and rep.differs_in == ["max steps"]
    steps = sorted(parse_command(c.text)["browsergym_env_args.max_steps"]
                   for c in rep.commands)  # fmt: skip
    assert steps == [15, 30]
    d = D.document(R.collect([tmp_path]))
    details = rows_of(d)[0]["details"]
    assert any("2 configurations (they differ in max steps)" in n for n in details["command_notes"])
    assert [c["label"] for c in details["commands"]][1].startswith("Configuration 2 · 1 run")


def test_a_variation_that_sets_the_device_is_not_another_configuration(tmp_path):
    sweep_runs(tmp_path, ["todo_add"], [[], ["device=phone"]])
    for config in tmp_path.glob("*/config.yaml"):  # the phone job records a phone
        data = yaml.safe_load(config.read_text())
        if data["app_overrides"] == ["device=phone"]:
            data["device"] = {"name": "phone", "viewport": [390, 844]}
            config.write_text(yaml.safe_dump(data))
    (row,) = R.collect([tmp_path]).rows
    rep = reproduce.commands(row.runs)
    assert rep.n_configs == 1 and len(rep.commands) == 1
    assert parse_command(rep.commands[0].text)["device"] == "desktop"
    episodes = dict(dict(reproduce.configuration(row.runs))["Tasks"])
    assert episodes["device"] == "varies: desktop 1920×1080, phone 390×844"


def test_hydras_recorded_overrides_win(tmp_path):
    sweep_runs(tmp_path, ["todo_add"], [[]])
    hydra = tmp_path / "0" / ".hydra"
    hydra.mkdir()
    (hydra / "overrides.yaml").write_text(yaml.safe_dump(
        ["agent=exact-agent", "agent.temperature=0.2", "parallel_tasks.task_names=[x]"]))
    (row,) = R.collect([tmp_path]).rows
    args = parse_command(reproduce.commands(row.runs).commands[0].text)
    assert args["agent"] == "exact-agent" and args["agent.temperature"] == 0.2
    assert args["parallel_tasks.task_names"] == ["todo_add"]  # the runs', not the record's


SECRETS = ("sk-SECRET123", "gpu-node-77", "/checkpoint/secret", "h100_secret", "acct_secret")


def test_nothing_private_reaches_the_page(tmp_path):
    """Keys, cluster nodes, paths, queues and accounts stay out of a page that
    gets shared: from the recorded overrides, the sweep command and the agent
    config alike. What re-running needs stays in."""
    private = ["agent.api_key=sk-SECRET123", "agent.hostname=gpu-node-77",
               "logs_dir=/checkpoint/secret/logs", "slurm_sweep_launcher.slurm_qos=h100_secret",
               "slurm_sweep_launcher.slurm_account=acct_secret", "mode=slurm_cluster",
               "use_wandb=True"]  # fmt: skip
    kept = ["agent=exact-agent", "agent.max_tokens=1024"]
    command = "uv run launch_parallel_agents.py " + " ".join(kept + private)
    sweep_runs(tmp_path, ["todo_add"], [[]],
               extra_agent={"api_key": "sk-SECRET123", "hostname": "gpu-node-77"},
               sweep_command=command)  # fmt: skip
    hydra = tmp_path / "0" / ".hydra"
    hydra.mkdir()
    (hydra / "overrides.yaml").write_text(yaml.safe_dump(kept + private))
    results = R.collect([tmp_path])
    published = json.dumps(page_doc(P.Page(results, background_seed=0).html()))
    for secret in SECRETS:
        assert secret not in published, secret
    (row,) = results.rows
    args = parse_command(reproduce.commands(row.runs).commands[0].text)
    assert args["agent"] == "exact-agent" and args["agent.max_tokens"] == 1024
    assert not {"agent.api_key", "agent.hostname", "logs_dir", "mode", "use_wandb"} & set(args)
    (tab,) = page_doc(P.Page(results, background_seed=0).html())["suites"].values()
    assert tab["commands"][0]["text"] == "uv run launch_parallel_agents.py " + " ".join(kept)


def test_configuration_reads_none_for_null_and_varies_for_differences(tmp_path):
    sweep_runs(tmp_path / "a", ["todo_add"], [[]], max_steps=15, seed=1)
    sweep_runs(tmp_path / "b", ["todo_add"], [DARK], max_steps=30, seed=1)
    (row,) = R.collect([tmp_path]).rows
    sections = {title: dict(items) for title, items in reproduce.configuration(row.runs)}
    assert sections["Agent"]["max_tokens"] == "none"
    assert sections["Agent"]["temperature"] == "default"
    assert sections["Agent"]["client"] == "vLLM"
    assert sections["Agent"]["observation"] == "screenshot"
    assert sections["Agent"]["history"] == "on"
    assert sections["Tasks"]["max steps"] == "varies: 15, 30"
    assert sections["Tasks"]["ends on"] == reproduce.DEFAULT_TERMINATION
    assert sections["Sweep"]["grid"] == "1 task × 2 variations"
    assert sections["Sweep"]["seed"] == "1"
    assert "Code" not in sections  # no commit recorded: no line
    config = rows_of(D.document(R.collect([tmp_path])))[0]["details"]["config"]
    assert ["max steps", "varies: 15, 30"] in {s["name"]: s for s in config}["Tasks"]["items"]


def test_reproduce_and_configuration_escape_hostile_strings(tmp_path):
    evil = "<img src=x onerror=alert(1)>"
    make_run(tmp_path / "0", task="todo_add", overrides=[f"apps/theme={evil}"],
             agent_extra={"hostname": evil, "action_parser": evil},
             extra={"agent_config_name": evil})  # fmt: skip
    html = P.Page(R.collect([tmp_path]), background_seed=0).html()
    assert "<img" not in html  # data only reaches the page base64-encoded
    (row,) = R.collect([tmp_path]).rows
    args = parse_command(reproduce.commands(row.runs).commands[0].text)
    assert args["parallel_tasks.app_variations"] == [[f"apps/theme={evil}"]]
    assert args["agent"] == evil


def test_tooltips_share_the_page_style():
    """Every tooltip is the page's own: one styled box, never the browser's
    title tooltip, and it sets the page's font (it sits outside .olb)."""
    import re

    js = (P.ASSETS / "leaderboard.js").read_text()
    assert not re.search(r"\btitle: ", js)
    css = (P.ASSETS / "leaderboard.css").read_text()
    tipbox = css[css.index(".tipbox {"):]
    tipbox = tipbox[: tipbox.index("}")]
    assert "font-family: var(--sans)" in tipbox and "background: var(--panel)" in tipbox


def test_the_reproduce_command_has_a_copy_button(tmp_path):
    sweep_runs(tmp_path, ["todo_add"], [[]])
    (command,) = rows_of(D.document(R.collect([tmp_path])))[0]["details"]["commands"]
    assert command["text"].startswith("uv run launch_parallel_agents.py")
    js = (P.ASSETS / "leaderboard.js").read_text()
    assert 'class: "copy"' in js and "navigator.clipboard.writeText" in js


def test_runs_with_a_bare_config_degrade_gracefully(tmp_path):
    job = tmp_path / "0"
    job.mkdir()
    (job / "config.yaml").write_text("task_name: todo_add\n")
    exp = job / "2025-01-01_00-00-00_AgentArgs_on_x_42"
    exp.mkdir()
    (exp / "summary_info.json").write_text(json.dumps({"cum_reward": 1.0}))
    results = R.collect([tmp_path])
    (row,) = results.rows
    rep = reproduce.commands(row.runs)
    assert rep.commands[0].agent_unknown
    assert parse_command(rep.commands[0].text)["agent"] == reproduce.UNKNOWN_AGENT
    sections = dict(reproduce.configuration(row.runs))
    assert set(sections) == {"Sweep"}
    notes = rows_of(D.document(results))[0]["details"]["command_notes"]
    assert any("replace AGENT_CONFIG" in n for n in notes)
    # Runs made outside discovery carry no setup at all.
    bare = R.Run("M", "t", "default", "1/2", True, False, 3, 0.0, "/x", "/")
    assert reproduce.configuration([bare]) == []
    assert "AGENT_CONFIG" in reproduce.commands([bare]).commands[0].text
    row.runs = [bare]
    assert D.details(row)["config"] == []  # the page says no config was found


def test_an_unrecorded_agent_config_is_matched_by_model_name(tmp_path, monkeypatch):
    configs = tmp_path / "agents"
    configs.mkdir()
    (configs / "the-one.yaml").write_text("model_name: org/Model-A\nmodel_pretty_name: Model-A\n")
    (configs / "other.yaml").write_text("model_name: org/Other\n")
    monkeypatch.setattr(reproduce, "AGENT_CONFIGS", configs)
    reproduce.guess_agent_config.cache_clear()
    make_run(tmp_path / "logs" / "0")
    results = R.collect([tmp_path / "logs"])
    (command,) = reproduce.commands(results.rows[0].runs).commands
    assert command.agent == "the-one" and command.agent_guessed
    notes = rows_of(D.document(results))[0]["details"]["command_notes"]
    assert any("the-one is the one in config/agent/" in n for n in notes)
    reproduce.guess_agent_config.cache_clear()


def test_each_model_has_a_page_with_totals_breakdowns_and_episodes(tmp_path):
    sweep_runs(tmp_path, ["todo_add", "todo_check"], [[], DARK])
    (row,) = rows_of(D.document(R.collect([tmp_path])))
    assert row["id"] == "Model-A" and row["logs"] == [str(tmp_path.resolve())]
    t = row["details"]["totals"]
    # 2 tasks × 2 variations: 4 episodes of 2 tasks, never "4 tasks".
    assert (t["episodes"], t["tasks"]) == (4, 2) and t["tokens"] is None
    themes = {b["value"]: (b["episodes"], b["tasks"]) for b in row["details"]["breakdowns"]["theme"]}
    assert themes == {"default": (2, 2), "dark": (2, 2)}
    (tab,) = D.document(R.collect([tmp_path]))["suites"].values()
    assert (tab["episodes"], tab["tasks"]) == (4, 2)
    js = (P.ASSETS / "leaderboard.js").read_text()
    # The page says tasks (one goal in one variation) and goals (distinct ones).
    assert 'label: "Tasks"' in js and 'label: "Goals"' in js and 'label: "Episodes"' not in js
    assert "episodes${ci}" not in js
    episodes = row["details"]["episodes"]
    assert len(episodes) == 4 and {e["theme"] for e in episodes} == {"default", "dark"}
    assert all(e["termination"] in ("success", "max_steps", "stopped") for e in episodes)
    # No run reported usage, so the Tokens column starts hidden.
    assert D.document(R.collect([tmp_path]))["tokens"] is False


def test_the_page_routes_a_model_by_hash_and_puts_configuration_above_reproduce():
    js = (P.ASSETS / "leaderboard.js").read_text()
    assert 'params.set("model", v.model)' in js  # #model=<name>, so a saved file has it
    panel = js[js.index("    config(row, d) {"):js.index("    /** The launcher commands")]
    assert panel.index('class: "config-grid"') < panel.index("this.reproduce(d)")
    # The Reproduce commands are folded until asked for.
    assert 'h("details", { class: "command reproduce" }' in js


def test_apps_layouts_and_endings_come_from_the_run():
    run = R.Run("M", "add_call_mom_to_my_todo", "x", "1/2", False, False, 30, 0.0, "/x", "/",
                overrides=("apps/theme=dark", "apps/todo/layout=kanban_board", "apps/maps/layout=bottom_sheet"),
                task_class="open_apps.tasks.tasks.AddToDoTask", ending="max_steps")  # fmt: skip
    assert (D.app_of(run), D.layout_of(run), D.theme_of(run)) == ("todo", "kanban_board", "dark")
    nav = R.Run("M", "nav", "x", "1/2", True, False, 3, 0.0, "/x", "/",
                overrides=("apps/todo/layout=kanban_board",),
                task_class="open_apps.tasks.tasks.NavigateToAppTask")  # fmt: skip
    assert (D.app_of(nav), D.layout_of(nav)) == ("multi-app", "kanban_board")
    assert D._episode(0, run)["termination"] == "max_steps"
    german = R.Run("M", "t", "x", "1/2", True, False, 3, 0.0, "/x", "/",
                   overrides=("apps/todo/content=german", "apps/maps/content=german", "apps/pop_ups=adversarial"),
                   task_class="open_apps.tasks.tasks.AddToDoTask")  # fmt: skip
    assert D.content_of(german) == "german, pop-ups adversarial"
    assert D.content_of(run) == "default"


class _Tty(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_the_status_line_draws_only_on_a_terminal(logs, monkeypatch):
    monkeypatch.setenv("TERM", "xterm")
    piped = io.StringIO()
    with progress.Status(piped) as status:
        R.collect([logs], status=status)
    assert not status.enabled and piped.getvalue() == ""
    tty = _Tty()
    with progress.Status(tty) as status:
        R.collect([logs], status=status)
    frames = tty.getvalue()
    assert status.enabled and "Reading runs [" in frames and "/5 (" in frames
    assert frames.endswith("\r\x1b[K")  # the line is cleared before the summary prints


def test_the_status_line_shows_counts_a_bar_and_what_is_left(monkeypatch):
    status = progress.Status(io.StringIO(), enabled=False)
    status.step("Scanning", "logs")
    status.advance(dirs=3)
    status.advance(dirs=2, runs=1)
    assert status.line().startswith("⠋ Scanning logs · 5 dirs · 1 runs · ")
    status.step("Reading runs", total=4)
    status.advance()
    monkeypatch.setattr(progress.time, "monotonic", lambda: status._step_started + 2)
    assert status.line() == "Reading runs [██████░░░░░░░░░░░░░░░░░░] 1/4 (25%) · 2.0s, ~6.0s left"
    assert [progress._seconds(s) for s in (4.25, 75, 7300)] == ["4.2s", "1m15s", "2h01m"]


def test_one_seed_task_seed_only_shows_where_an_older_run_pinned_it(tmp_path):
    old = make_run(tmp_path / "old", task="a", reward=0.0, started="2025-01-01_10-00-00")
    # A newer run of the same cell, written with task_seed following seed.
    new = make_run(tmp_path / "new", task="a", reward=1.0, started="2025-01-02_10-00-00",
                   extra={"browsergym_env_args": {"task_seed": 233, "max_steps": 30}})  # fmt: skip
    results = R.collect([tmp_path])
    # One seed per run: the old 233/42 and the new 233/233 are the same cell,
    # so the newer run replaces the older one.
    assert [r.exp_dir for r in results.runs] == [str(new)] and results.duplicates == 1
    assert results.runs[0].seed == "233"
    (cmd,) = reproduce.commands(results.runs).commands
    assert "task_seed" not in cmd.text and "seed=233" in cmd.text
    sections = dict(reproduce.configuration(results.runs))
    assert "task seed" not in dict(sections["Sweep"])
    old_runs = [R.read_run(old, R.read_config(old.parent / "config.yaml"), tmp_path)]
    old_setup = reproduce.setup_from_config(R.read_config(old.parent / "config.yaml"), old.parent / "config.yaml")
    assert old_setup.task_seed == "42" and old_runs[0].seed == "233"


def test_tba_lists_named_and_swept_models_until_they_have_runs(tmp_path):
    sweep = "uv run launch_parallel_agents.py agents=Model-A,Late-Model-computer-use tasks=default_tasks"
    make_run(tmp_path / "s" / "0", agent="Model-A", extra={"sweep_command": sweep,
             "agent_config_name": "Model-A-computer-use"})  # fmt: skip
    results = R.collect([tmp_path])
    (tab,) = D.document(results, ["Next-Model", "model-a", "next-model"])["suites"].values()
    # Model-A has runs (its display name, any case); the sweep's other agent
    # and the named model don't, each listed once.
    assert tab["tba"] == [
        {"name": "Next-Model", "source": "added"},
        {"name": "Late-Model-computer-use", "source": "sweep"},
    ]
    # A row matches by its agent config too, and carries it for the page.
    (row,) = tab["rows"]
    assert row["aliases"] == ["Model-A-computer-use"]
    (tab,) = D.document(results, ["MODEL-A-COMPUTER-USE"])["suites"].values()
    assert [e["name"] for e in tab["tba"]] == ["Late-Model-computer-use"]


def test_a_tba_model_leaves_the_list_once_its_runs_are_in(tmp_path):
    sweep = "uv run launch_parallel_agents.py agent=Late-Model"
    make_run(tmp_path / "s" / "0", agent="Model-A", extra={"sweep_command": sweep})
    assert [e["name"] for e in rows_tba(tmp_path)] == ["Late-Model"]
    make_run(tmp_path / "s" / "1", agent="Late-Model", extra={"sweep_command": sweep})
    assert rows_tba(tmp_path) == []


def rows_tba(path: Path) -> list[dict]:
    (tab,) = D.document(R.collect([path]))["suites"].values()
    return tab["tba"]


def test_swept_agents_reads_agent_and_agents():
    assert D.swept_agents("uv run x.py agents=A,B, tasks=t") == ["A", "B"]
    assert D.swept_agents("uv run x.py 'agent=C' agent.hostname=auto") == ["C"]
    assert D.swept_agents("unbalanced 'quote") == []


def test_tba_alone_still_writes_a_page(tmp_path, capsys):
    out = tmp_path / "board.html"
    assert cli.main([str(tmp_path / "empty"), "--tba", "Model-X,Model-Y", "--tba", "Model-Z",
                     "--out", str(out), "--background-seed", "0"]) == 0  # fmt: skip
    (tab,) = page_doc(out.read_text())["suites"].values()
    assert [e["name"] for e in tab["tba"]] == ["Model-X", "Model-Y", "Model-Z"]
    assert "TBA (no finished runs yet): Model-X, Model-Y, Model-Z" in capsys.readouterr().out


def test_the_page_fades_tba_rows_and_adds_models_from_a_folded_form():
    js = (P.ASSETS / "leaderboard.js").read_text()
    css = (P.ASSETS / "leaderboard.css").read_text()
    # TBA rows come after the ranked ones, unranked and not links.
    assert "sorted.map((row) => this.tr(row, cols)), tba.map((e) => this.tbaTr(e, cols))" in js
    tba_tr = js[js.index("    tbaTr(entry, cols) {"):js.index("    agentCell(row) {")]
    assert 'class: "row tba"' in tba_tr and "model-link" not in tba_tr
    assert ".board tbody tr.tba > *" in css and "opacity" in css
    # The form is folded, and what it adds is kept per tab in this browser.
    assert 'h("details", { class: "add-model", open: this.adding }' in js
    assert "localStorage.setItem(TBA_KEY + this.suite" in js
    # A table with only TBA rows still shows.
    assert "rows.length || tba.length ? this.table(rows, tab, tba)" in js


# --- action logs ------------------------------------------------------------------

LOOP = "browsergym.experiments.loop - INFO - "


def write_experiment_log(exp: Path, steps: list[tuple[str, str]]) -> None:
    """BrowserGym's experiment.log: each step's reasoning, then its action."""
    lines = ["2026-12-09 19:27:03,717 - 1 - root - INFO - Initializing agent", "The prompt is:", "# User Instructions"]
    for i, (think, action) in enumerate(steps):
        lines += [f"2026-12-09 19:27:{10 + i:02d},458 - 1 - {LOOP}{think}", "", "action:", action, ""]
    lines.append(f"2026-12-09 19:27:59,891 - 1 - {LOOP}Saving summary info.")
    (exp / "experiment.log").write_text("\n".join(lines) + "\n")


def test_the_action_log_is_read_from_experiment_log(tmp_path):
    exp = make_run(tmp_path / "0")
    write_experiment_log(exp, [("I'll open Contacts.", "mouse_click(x=1205, y=1047)"),
                               ("Now type the name.\nIt is Bob.", 'click_and_type(x=10, y=20, text="Bob")')])  # fmt: skip
    trace = R.read_trace(exp)
    assert trace["steps"] == [
        {"step": 0, "action": "mouse_click(x=1205, y=1047)", "think": "I'll open Contacts.", "error": None},
        {"step": 1, "action": 'click_and_type(x=10, y=20, text="Bob")', "think": "Now type the name.\nIt is Bob.", "error": None},
    ]  # fmt: skip
    assert trace["final_action"] == 'click_and_type(x=10, y=20, text="Bob")'


def test_episode_json_steps_win_over_the_log_and_keep_their_errors(tmp_path):
    exp = make_episode(tmp_path / "0", extra={"steps": [
        {"step": 0, "action": "noop()", "think": "wait", "last_action_error": ""},
        {"step": 1, "action": "mouse_click(x=1, y=2)", "think": "x" * 5000, "last_action_error": "no element"},
    ], "termination": {"reason": "max_steps", "final_action": "mouse_click(x=1, y=2)", "err_msg": None}})  # fmt: skip
    write_experiment_log(exp, [("ignored", "go_back()")])
    trace = R.read_trace(exp)
    assert [s["action"] for s in trace["steps"]] == ["noop()", "mouse_click(x=1, y=2)"]
    assert trace["steps"][0]["error"] is None and trace["steps"][1]["error"] == "no element"
    assert len(trace["steps"][1]["think"]) <= R.THINK_CHARS + 1  # long reasoning is cut
    assert trace["final_action"] == "mouse_click(x=1, y=2)"


def test_a_run_with_no_log_has_no_trace(tmp_path):
    assert R.read_trace(make_run(tmp_path / "0")) is None


def test_a_seeded_sample_of_each_apps_runs_carries_its_action_log(tmp_path):
    root = tmp_path / "logs"
    for i in range(6):
        for app_task, cls in (("todo_add", "AddToDoTask"), ("cal_add", "AddEventTask")):
            exp = make_run(root / f"{app_task}-{i}", task=f"{app_task}_{i}",
                           extra={"tasks": {f"{app_task}_{i}": {"goal": "g", "_target_": f"x.{cls}"}}})  # fmt: skip
            write_experiment_log(exp, [("think", f"noop()  # {app_task} {i}")])
    (tab,) = D.document(R.collect([root]))["suites"].values()
    episodes = tab["rows"][0]["details"]["episodes"]
    sampled = [e for e in episodes if e.get("trace")]
    by_app = {}
    for e in sampled:
        by_app.setdefault(e["app"], []).append(e)
    assert {a: len(es) for a, es in by_app.items()} == {"todo": D.SAMPLE_PER_APP, "calendar": D.SAMPLE_PER_APP}
    assert all(e["final_action"] for e in sampled)
    unsampled = [e for e in episodes if not e.get("trace")]
    assert len(unsampled) == 12 - 2 * D.SAMPLE_PER_APP and all("final_action" not in e for e in unsampled)
    # the same runs every build, so the page is reproducible
    (again,) = D.document(R.collect([root]))["suites"].values()
    again = again["rows"][0]["details"]["episodes"]
    assert [e["task"] for e in again if e.get("trace")] == [e["task"] for e in sampled]


def test_rsync_copies_what_the_action_log_needs():
    assert "--include='episode.json'" in cli.RSYNC and "--include='experiment.log'" in cli.RSYNC


# --- the page: columns, tooltips, mistakes and examples ----------------------------


def _js() -> str:
    return (P.ASSETS / "leaderboard.js").read_text()


def test_the_columns_menu_starts_from_helpful_defaults():
    js = _js()
    start, end = js.index("  const COLUMNS = ["), js.index("  const DEFAULT_SORT")
    specs = js[start:end]
    on = {key for key in ("success", "steps_passed", "steps_failed", "episodes") if f'key: "{key}"' in specs}
    assert on == {"success", "steps_passed", "steps_failed", "episodes"}
    for key in ("success", "steps_passed", "steps_failed", "episodes"):
        line = specs[specs.index(f'key: "{key}"'):]
        assert "on: true" in line[: line.index("description")]
    for key in ("total_steps", "tasks", "tokens"):
        line = specs[specs.index(f'key: "{key}"'):]
        assert "on: true" not in line[: line.index("description")]
    assert specs.count("locked: true") == 2  # rank and model always show
    # The menu replaced the Tokens toggle, and the choice lives in the URL.
    assert "columnsMenu()" in js and '"Reset to defaults"' in js and 'data-toggle": "tokens"' not in js
    assert 'params.set("cols"' in js and 'params.has("tokens")' in js  # old links still work


def test_headers_have_real_tooltips_not_native_titles():
    js = _js()
    assert "title: col.description" not in js
    assert '"data-tip": col.description' in js and 'role: "tooltip"' in js
    # one tooltip, shown on hover, focus and tap, and named for screen readers
    tips = js[js.index("    tips() {"):js.index("    disconnectedCallback()")]
    for event in ('"pointerover"', '"focusin"', '"click"', '"Escape"'):
        assert event in tips
    assert 'setAttribute("aria-describedby", "olb-tip")' in tips
    # every column says what it is, and the breakdown and episode headers do too
    specs = js[js.index("  const COLUMNS = ["):js.index("  const DEFAULT_SORT")]
    assert specs.count("description:") == specs.count("key:")
    assert ".map(headCell)" in js and js.count(".map(headCell)") >= 3


def test_a_mistake_count_scrolls_its_slice_into_view():
    js = _js()
    assert "this.jumpToMistakes(inSlice)" in js and "this.jumpToMistakes(() => true)" in js
    jump = js[js.index("    jumpToMistakes(inSlice) {"):js.index("    mediaURL(row, e, name) {")]
    assert 'examples: "mistakes"' in jump and "scrollIntoView" in jump and "list.scrollTo" in jump
    assert '"in-slice"' in js


def test_the_examples_list_scrolls_instead_of_paging():
    js, css = _js(), (P.ASSETS / "leaderboard.css").read_text()
    assert "LIST_PAGE" not in js and "Show all" not in js
    rule = css[css.index(".episode-list {\n  min-width: 0;"):]
    assert "max-height:" in rule[: rule.index("}")] and "overflow: auto" in rule[: rule.index("}")]
    assert ".episodes thead th {\n  position: sticky;" in css


def test_sampled_runs_have_an_action_logs_tab_and_table():
    js = _js()
    assert '["actions", "Action logs"]' in js
    trace = js[js.index("    trace(row, e) {"):js.index("    footnote() {")]
    assert 'h("table", { class: "board actions" }' in trace and '"Reasoning"' in trace
