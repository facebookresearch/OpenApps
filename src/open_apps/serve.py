"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

``serve=vllm``: a vLLM server for one sweep, beside its local jobs.

``launch_parallel_agents.py serve=vllm agent=<self-hosted agent>`` starts
``vllm serve <agent.model_name>`` bound to ``127.0.0.1`` on a free port, waits
until it lists the model, points every job's agent at it, runs the sweep and
stops the server, however the sweep ends. Nothing outside the machine has to
reach the server, so on a GPU node a whole benchmark is one ``sbatch`` of one
command (no separate server job, no compute-to-compute port). Settings:
``config/serve/vllm.yaml``.

vLLM is not a dependency of this project (its torch/CUDA pin would fight the
agents'); ``serve.command`` names the binary, by default the one in
``$VLLM_VENV`` (``~/venvs/vllm``), else ``vllm`` on ``PATH``.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import socket
import subprocess
import time
import urllib.error
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Optional, Sequence

from omegaconf import DictConfig

from open_apps.launcher import stop_process_group

#: Agent ``client_type`` values that talk to a vLLM server.
VLLM_CLIENTS = ("vllm",)
_LOG_TAIL = 40


class ServeError(RuntimeError):
    """The server could not be started, or died."""


def served_model(jobs: Sequence[DictConfig]) -> Optional[str]:
    """The one checkpoint the jobs' vLLM agents use, or None when none is
    self-hosted. A server serves one model: two prompt variants of a
    checkpoint (``agents=a,b``) share it, two checkpoints cannot."""
    models = {
        str(job.agent.model_name)
        for job in jobs
        if str(job.agent.get("client_type", "")) in VLLM_CLIENTS
    }
    if len(models) > 1:
        raise ServeError(
            f"serve=vllm serves one model, but these jobs use {sorted(models)}; "
            "launch one sweep per checkpoint"
        )
    return next(iter(models), None)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def visible_gpus() -> int:
    """GPUs this process may use: ``CUDA_VISIBLE_DEVICES``, else
    ``nvidia-smi -L``; 0 when neither says."""
    visible = os.environ.get("CUDA_VISIBLE_DEVICES")
    if visible is not None:
        return len([d for d in visible.split(",") if d.strip()])
    if shutil.which("nvidia-smi") is None:
        return 0
    try:
        out = subprocess.run(
            ["nvidia-smi", "-L"], capture_output=True, text=True, timeout=30, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return 0
    return sum(1 for line in out.splitlines() if line.startswith("GPU "))


def vllm_binary(command: Optional[str]) -> list[str]:
    """``serve.command`` split, or the vllm in ``$VLLM_VENV``, else on PATH."""
    if command:
        return shlex.split(str(command))
    venv = Path(os.environ.get("VLLM_VENV", Path.home() / "venvs" / "vllm"))
    if (venv / "bin" / "vllm").is_file():
        return [str(venv / "bin" / "vllm")]
    found = shutil.which("vllm")
    if found:
        return [found]
    raise ServeError(
        f"serve=vllm: no vllm binary in {venv}/bin or on PATH. Create the env once with\n"
        f"  uv venv --python 3.11 {venv}\n"
        f"  uv pip install --python {venv}/bin/python vllm\n"
        "or set serve.command (a container wrapper works too)."
    )


def vllm_command(serve: DictConfig, model: str, port: int) -> list[str]:
    """The ``vllm serve`` command line, without ``--api-key``: the caller adds
    it when starting the server, so the printed command never holds the key."""
    tensor_parallel = serve.get("tensor_parallel_size") or visible_gpus()
    return [
        *vllm_binary(serve.get("command")),
        "serve", model,
        "--host", "127.0.0.1",
        "--port", str(port),
        *(["--tensor-parallel-size", str(tensor_parallel)] if tensor_parallel else []),
        *[str(a) for a in serve.get("extra_args") or []],
    ]  # fmt: skip


def lists_model(port: int, api_key: str, model: str) -> bool:
    """Whether the server on ``port`` answers ``/v1/models`` with ``model``."""
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/v1/models",
        headers={"Authorization": f"Bearer {api_key}"},
    )
    try:
        with urllib.request.urlopen(request, timeout=5) as response:
            data = json.load(response)
    except (OSError, ValueError, urllib.error.URLError):
        return False
    return any(m.get("id") == model for m in data.get("data", []))


def _tail(log: Path) -> str:
    try:
        lines = log.read_text(errors="replace").splitlines()
    except OSError:
        return ""
    return "\n".join(lines[-_LOG_TAIL:])


class Server:
    """A running server: where it listens, and whether it still does."""

    def __init__(self, process: subprocess.Popen, port: int, model: str, log: Path):
        self.process, self.port, self.model, self.log = process, port, model, log

    def check(self) -> None:
        """Raise if the server has exited: every episode would fail slowly."""
        code = self.process.poll()
        if code is not None:
            raise ServeError(
                f"vLLM exited (code {code}) during the sweep; last lines of {self.log}:\n"
                + _tail(self.log)
            )


@contextmanager
def vllm_server(
    serve: DictConfig, model: str, api_key: str, log: Path
) -> Iterator[Server]:
    """Serve ``model`` on a free localhost port until the block exits."""
    port = int(serve.get("port") or free_port())
    command = vllm_command(serve, model, port)
    log.parent.mkdir(parents=True, exist_ok=True)
    print(f"Serving {model} on 127.0.0.1:{port} (log: {log})")
    print("  " + shlex.join(command) + " --api-key ***")
    with open(log, "ab") as out:
        # Its own process group, so stopping it also stops vLLM's workers.
        process = subprocess.Popen(
            [*command, "--api-key", api_key], stdout=out, stderr=subprocess.STDOUT, start_new_session=True
        )
    server = Server(process, port, model, log)
    try:
        deadline = time.monotonic() + float(serve.get("startup_timeout", 5400))
        while not lists_model(port, api_key, model):
            server.check()
            if time.monotonic() > deadline:
                raise ServeError(
                    f"vLLM did not list {model} within {serve.get('startup_timeout')}s; "
                    f"last lines of {log}:\n" + _tail(log)
                )
            time.sleep(float(serve.get("poll_interval", 5)))
        print(f"vLLM is serving {model}")
        yield server
    finally:
        stop_process_group(process, timeout=30)
        print("vLLM stopped")
