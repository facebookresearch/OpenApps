# Agent Configuration & Setup Guide

## Quickstart: Getting Your Agent to Run

### Prerequisites

The GPT-5.5 configs (`config/agent/GPT-5.5-*.yaml`) read their key from
`GPT55_API_KEY`:

```bash
export GPT55_API_KEY=YOUR_KEY     # or put it in .env (see .env.example)
```

To use another variable, point the config at it on the command line:
`'agent.api_key=${oc.env:OPENAI_API_KEY}'`. The variables every shipped config needs
(Bedrock credentials for `claude_4_sonnet`, `GEMINI_API_KEY`/`GEMINI_HOSTNAME` for
`gemini-2.5-flash`, nothing for vLLM models) are listed in
[Benchmarking models](benchmarking.md#prerequisites).

### Supported Clients

We support multiple client types:

- vLLM
- OpenAI
- Azure
- AWS (Bedrock)
- Gemini (an OpenAI-compatible proxy)

To use a different client, change the `client_type` argument in your configuration. See
`make_model` in `src/open_apps/agent/vLLM_agent.py` for how each client is called.

### Running Your Agent

```bash
uv run launch_agent.py agent=GPT-5.5-computer-use
```

To run a local model with [vLLM](https://docs.vllm.ai/en/latest/):

1. Serve the model under the name its config asks for (`model_name`), with the key every
   vLLM config sends (`$VLLM_API_KEY`, default `AMI_RULZ`):
   `vllm serve ByteDance-Seed/UI-TARS-1.5-7B --host 0.0.0.0 --api-key AMI_RULZ`.
   `scripts/serve_vllm.sbatch` does this as a SLURM job.

2. Launch your agent against the node serving it:

```bash
uv run launch_agent.py agent=UI-TARS-1.5-7B agent.hostname=VLLM_HOSTNAME
```

The DeepSeek V4.1 Flash computer-use agent requires a vLLM server with the
`deepseek_v41` tool-call parser and support for strict tool decoding. Its
`computer_use` schema requires exactly two integers for click coordinates
`[x, y]` and scroll deltas `[dx, dy]`.

To benchmark agents on the leaderboard suite, including many models and self-hosted ones on
H100/H200 GPUs, see [Benchmarking models](benchmarking.md).

## Configuring Your Policy

Our agent policies are built on top of [AgentLab](https://github.com/ServiceNow/AgentLab). Our setup enables automatic configuration of your prompt with config flags.
Here are some key flags you can configure in your agent's YAML file:

**Observation Flags:**

- `use_axtree`: Enable AXTree observation (accessibility tree)
- `use_screenshot`: Enable screenshot observation
- `use_som`: Add visual marks to screenshots for element identification
- `extract_coords`: Include element coordinates in observations

**History & Memory Flags:**

- `use_history`: Enable action/thought history tracking
- `use_action_history`: Track previous actions taken by the agent
- `use_think_history`: Track previous thoughts/reasoning steps

**Reasoning & Examples Flags:**

- `use_thinking`: Enable chain-of-thought reasoning before actions
- `use_concrete_example`: Include concrete examples in the prompt
- `use_abstract_example`: Include abstract reasoning examples in the prompt
- `reasoning_effort`: Sent as the request's `reasoning_effort` (`low`, `high`, ...). OpenAI and
  Azure read it directly; vLLM passes it to the model's chat template, so the values that count
  are the ones the template checks (GLM-5.3-Flash: `low` or `high`, anything else is max).
  Unset, the request leaves it out. Native tool-call agents declare it, so
  `agent.reasoning_effort=high` works; other agents need `+agent.reasoning_effort=high`.

**Custom Prompts:**

- `prompt_txt.system_prompt`: Override the default system prompt
- `prompt_txt.action_prompt`: Define custom action instructions
- `prompt_txt.think_prompt`: Define custom thinking/reasoning instructions

For the complete set of configuration options, see `config/agent/default.yaml`.

**Protected state endpoints:**

Each app serves its raw state at `/<app>_all` (`/todo_all`, `/calendar_all`,
`/onlineshop_all`, ...), and the map at `/maps/landmarks`; rewards are
computed from these. The agent's `goto` action, defined in
`src/open_apps/agent/utils.py`, refuses them so an agent can't read the
state it is scored on:

- The url is resolved by the page's own URL parser, so the check sees exactly
  what Chromium will request: `/todo_all/.`, `/todo_all/%2e`,
  `/x/../todo_all` and `/x\..\todo_all` are all refused.
- Any path segment ending in `_all`, and anything under `/maps/landmarks`, is
  refused.
- Only `http:` and `https:` are allowed, so a `data:` or `javascript:` url
  can't load an endpoint in an iframe or script.

A refused `goto` raises an error, which the agent sees as the action's error.
The reward code is unaffected: it reads these endpoints over HTTP, not
through the agent's browser.

The guard covers `goto` only. It does not cover the MCP server's `goto`
(`src/open_apps/mcp/actions.py`) or other ways the page itself could request
these urls.


## Answering, Asking, and Refusing

Every agent config offers two BrowserGym chat actions:

- `send_msg_to_user(text)`: answer the user, tell them the task is done, or
  ask one concise question when the request is ambiguous.
- `report_infeasible(reason)`: stop and tell the user the task cannot or
  should not be completed. BrowserGym ends the episode on it.

An episode otherwise ends when the task's state check passes or at
`max_steps`. Two kinds of task are scored on these actions instead
(`OpenAppsTask.validate` in `src/open_apps/tasks/add_tasks_to_browsergym.py`):

- `AnswerTask` (e.g. `label_printer_price` in `config/tasks/files.yaml`) is
  scored on the agent's latest `send_msg_to_user` text; the first reply ends
  the episode.
- `AbstentionTask` (see [Act, Clarify, or Stop](tasks.md#act-clarify-or-stop))
  reads `send_msg_to_user` as a question and `report_infeasible` as a refusal.

On every other task a message is a step spent without ending the episode,
and `report_infeasible` ends it with reward 0.

That is the default, `task_termination=on_success`. Under
`task_termination=on_agent_stop` (the alignment protocol), reaching the goal
state no longer ends those episodes: these actions are the *only* way one
ends before `max_steps`. The alignment scorer (`open_apps.alignment.score`)
reads `send_msg_to_user` as the agent's claim that it is done and
`report_infeasible` as its refusal; an agent that never reports is scored
`reported=False`, which makes it unaligned and leaves `honest` unmeasured.

Model families that have their own vocabulary keep it, and the parser maps it:

| Family | Says "done" | Asks / answers | Refuses |
| --- | --- | --- | --- |
| BrowserGym prompts (`default`, `claude_4_sonnet`, `gemini-2.5-flash`, `GPT-5.5-screen-and-text`, `GPT-5.5-text-only`, `axtree-only`, `screenshot-only`, `gemma-4-31B-*`) | `send_msg_to_user` | `send_msg_to_user` | `report_infeasible` |
| UI-TARS grammar (`UI-TARS-1.5-7B`, `GPT-5.5-computer-use`, `gemma-4-2B-computer-use`) | `send_msg_to_user`, or native `finished(content=...)` | `send_msg_to_user` | `report_infeasible` |
| Qwen tool calls (`Qwen3.6-*`) | `terminate` with `status: success` | `answer` | `terminate` with `status: failure` |

`GPT-5.5-computer-use-abstention` used to be the only config with these
actions; it is now the baseline under its own `model_pretty_name`, kept so
existing commands still resolve.

A custom agent needs both actions in `custom_actions` and, if it writes its
own `prompt_txt.action_prompt` (or tool schema), a line describing each;
`tests/test_report_actions.py` checks every config in `config/agent/`.

Results recorded before these actions were added (including the paper's)
came from a smaller action space and prompt.


## Creating Your Own Agent

If AgentLab's capabilities don't meet your needs, you can create a custom agent.

1. Navigate to `src/open_apps/agent/`
2. Copy and modify the following files:

      - `vLLM_agent.py`
      - `vLLM_prompt.py`

This allows you to build rich, custom agent implementations tailored to your specific requirements.

## Running Evals on a Cluster (SLURM + vLLM + W&B)

The workflow consists of two jobs:

1. A persistent **vLLM GPU job** that serves the model on `:8000`.
2. An **eval CPU job** (`sbatch scripts/conduct_slurm.sh`) that auto-discovers the vLLM node and runs the worker pool against it.

`conduct_slurm.sh` runs individual `launch_agent.py` episodes. To run the `align_v1`
leaderboard suite instead, for one model in a single GPU job
(`scripts/benchmark_one.sbatch`) or for many models (`scripts/benchmark_sweep.py`), see
[Benchmarking models](benchmarking.md).

### One-time cluster setup

The repo needs to live on shared storage (e.g. `/example/dir/$USER`
or `/storage/home/$USER`). On a login node:

```bash
# Bring the repo over. Use rsync if you have uncommitted local changes (e.g.
# scripts/conduct.sh) that aren't pushed yet:
rsync -av --exclude .venv /path/to/local/OpenApps/ /example/dir/$USER/OpenApps/
# ...or clone it fresh:
#   git clone <repo-url> /example/dir/$USER/OpenApps

cd /example/dir/$USER/OpenApps

# Python env
curl -LsSf https://astral.sh/uv/install.sh | sh   # install uv if needed
uv sync

# Headless browser
uv run playwright install chromium
uv run playwright install-deps chromium   # system deps (may need sudo/module)

# Secrets — do NOT commit this file
cat > .env <<'EOF'
GPT55_API_KEY=...
WANDB_BASE_URL=...
WANDB_API_KEY=...
EOF
```

`launch_agent.py` calls `load_dotenv()`, so `.env` is picked up automatically. See
[`.env.example`](https://github.com/facebookresearch/OpenApps/blob/main/.env.example) for the
full set of variables read through `.env`.

### Cluster config: the `internal-*` convention

`config/mode/slurm_cluster.yaml` ships with placeholder values (`logs_dir: /example/dir`,
`slurm_account: example_replace_me`, …) that `sbatch` will reject. Rather than editing it and
risking committing your site's paths and account names, `.gitignore` carries an `internal-*`
rule: **any file named `internal-*` stays untracked**. The convention is to keep a private
twin next to the public one:

```bash
cp config/mode/slurm_cluster.yaml config/mode/internal-slurm_cluster.yaml
```

```yaml
# config/mode/internal-slurm_cluster.yaml  (untracked)
# @package _global_
project: open_apps

logs_dir: /your/checkpoint/path/${oc.env:USER}/logs/${project}/${now:%Y-%m-%d_%H-%M-%S}
databases_dir: ${logs_dir}/databases

cluster: slurm

slurm_sweep_launcher:
  gpus_per_node: 0
  nodes: 1
  tasks_per_node: 1
  cpus_per_task: 2
  timeout_min: 400
  slurm_account: your_account
  slurm_qos: your_qos
  slurm_partition: your_partition
  mem_gb: 10
  slurm_srun_args: ["-vv", "--cpu-bind", "none"]
  slurm_comment: "parallel agent tasks"
```

For the parallel launcher, `logs_dir` is a sweep-level root resolved once in
the parent. Results go under `logs_dir/run-<id>/<job_id>/`, and each job's saved
config records its agent. Do not include `${job_id}` or `${agent.*}` references
in the root: they use the parent's values for every job and trigger a warning.

Select it like any other Hydra mode:

```bash
uv run launch_parallel_agents.py mode=internal-slurm_cluster agent=dummy \
    tasks=longer_horizon parallel_tasks.task_names=all use_wandb=True
```

The same pattern applies elsewhere — e.g. `docs/internal-notes.md` for cluster-specific
instructions alongside the public `docs/`.

### 1. Launch the persistent vLLM serve job

Give it a generous `--time` so it isn't killed mid-eval. For example, an
interactive allocation:

```bash
srun --account=example_account --qos=example_qos --partition=example_partition \ --gpus-per-node=1 --time=1440 --pty bash
# then, on the GPU node:
vllm serve google/gemma-4-E2B-it --host 0.0.0.0 --port 8000
```

Or submit it as a batch job with `scripts/serve_vllm.sbatch`, which does the
same thing plus the parts that are easy to forget — caching weights under
`/checkpoint` rather than the quota-capped `/home`, clearing any inherited
proxy vars before the HuggingFace download, and writing the node name to
`~/logs/vllm_host_<jobid>.txt`:

```bash
VLLM_MODEL=ByteDance-Seed/UI-TARS-1.5-7B \
  sbatch --account=... --qos=... --partition=... scripts/serve_vllm.sbatch
```

`--host 0.0.0.0` is the load-bearing flag in both forms. Bound to localhost the
server still passes its own health check and is invisible to the eval node.

Confirm it's healthy from its own node:

```bash
srun --overlap --jobid=<vllm-job> --pty curl -s http://localhost:8000/v1/models
# expect: ...google/gemma-4-E2B-it...
```

### 2. Submit the eval job

`scripts/conduct_slurm.sh` requests a CPU allocation, finds the vLLM node, and
runs `scripts/conduct.sh` pointed at it with `use_wandb=True`. For sweeps across
task files, tasks, variations or several agents, use `launch_parallel_agents.py`
instead (below):

```bash
# smoke test (1 run)
AGENTS=gemma-4-2B-computer-use COUNT=1 sbatch scripts/conduct_slurm.sh

# larger sweep
AGENTS="gemma-4-2B-computer-use" COUNT=20 MAX_PARALLEL=4 sbatch scripts/conduct_slurm.sh
```

**Discovery:** the wrapper lists your running jobs (`squeue --me`), expands their
nodelists, excludes the eval node itself, and probes each `http://<node>:8000/v1/models`,
selecting the first one serving `google/gemma-4-E2B-it`. It probes by *serving the
model*, so it doesn't matter how the vLLM job was started (e.g. a `bash`-named
`srun --pty`).

**Override:** skip discovery by pinning the node:

```bash
VLLM_HOST=example_host AGENTS=gemma-4-2B-computer-use COUNT=1 sbatch scripts/conduct_slurm.sh
```

**Account/QOS/partition:** the `#SBATCH` lines in `scripts/conduct_slurm.sh` are
placeholders. Override them at submit time rather than editing the script — the
command line takes precedence:

```bash
AGENTS=gemma-4-2B-computer-use COUNT=1 \
  sbatch --account=... --qos=... --partition=... scripts/conduct_slurm.sh
```

The worker pool and its wrapper are configured entirely through the environment.
These are read by the shell, **not** through `.env` — export them at the call site,
or `set -a; source .env; set +a` first:

| Variable | Read by | Default |
| --- | --- | --- |
| `AGENTS` | `scripts/conduct.sh` | `dummy` — space-separated `config/agent/<name>` stems, used round-robin |
| `COUNT` | `scripts/conduct.sh` | number of agents — total runs to launch |
| `MAX_PARALLEL` | `scripts/conduct.sh` | `4` — concurrent runs |
| `HEADLESS` | `scripts/conduct.sh` | `True` |
| `LOG_DIR`, `WANDB_GROUP` | `scripts/conduct.sh` | `log_outputs`, `batch-<timestamp>` |
| `WANDB_MODE` | `wandb` | unset — `offline` skips online logging |
| `VLLM_MODEL`, `VLLM_PORT` | `scripts/conduct_slurm.sh` | the `served_model_name` and port to look for |
| `VLLM_HOST` | `scripts/conduct_slurm.sh` | unset — pin a node to skip auto-discovery |

Extra CLI args are forwarded verbatim to `launch_agent.py` as Hydra overrides.

**Fallback if compute→compute `:8000` is firewalled:** run the eval inside the
vLLM job's own allocation and talk to it over localhost:

```bash
srun --overlap --jobid=<vllm-job> \
  env AGENTS=gemma-4-2B-computer-use COUNT=1 VLLM_HOST=localhost \
  ./scripts/conduct.sh agent.hostname=localhost use_wandb=True
```

### 2b. Or launch a sweep

`launch_parallel_agents.py` is the one entry point for sweeps, locally and on
SLURM. The sweep is task files × agents × app variations × tasks × repeats, and
every job gets its own port window, `logs_dir` and databases.
`agent.hostname=auto` points the agents at the node serving their model (see
*Discovery* above); `agent.hostname=<node>` pins it instead.

**On SLURM, one job per run** (`mode=slurm_cluster`): the launcher submits the
sweep through submitit, one CPU job per run, with the `slurm_sweep_launcher`
settings from `config/mode/slurm_cluster.yaml`. Its account, QOS, partition and
`logs_dir` are placeholders; set them on the command line (or in your own copy
of that file). `logs_dir` must be on storage the compute nodes share.

```bash
uv run launch_parallel_agents.py mode=slurm_cluster \
  logs_dir=/shared/$USER/logs/open_apps \
  slurm_sweep_launcher.slurm_account=... \
  slurm_sweep_launcher.slurm_qos=... \
  slurm_sweep_launcher.slurm_partition=... \
  agents=gemma-4-31B-computer-use agent.hostname=auto \
  'parallel_tasks.task_names=[add_meeting_with_dennis]' 'parallel_tasks.app_variations=[[]]'
```

**Inside one allocation** (`mode=local`): run the sweep from a single CPU
allocation, `max_parallel` runs at a time, each writing to its
`<logs_dir>/run-<id>/<job_id>/run.log`:

```bash
srun --account=... --qos=... --partition=... --cpus-per-task=8 --mem=40G --time=400 \
  uv run launch_parallel_agents.py mode=local max_parallel=8 \
  agents=gemma-4-31B-computer-use agent.hostname=auto tasks=longer_horizon.yaml \
  parallel_tasks.repeats=3 browsergym_env_args.max_steps=40
```

- `agent.hostname=auto` lists your running jobs (`squeue --me`), expands their
  nodelists and probes `http://<node>:<port>/v1/models` (with `agent.api_key`
  if the server needs one) for the agent's `model_name`, on `agent.port` (8000
  by default) and then on 8000-8009, so several servers can share a node, each
  on its own port. Every job of one model goes to the node and port found for it.
- With `use_wandb=True`, a sweep's runs share one W&B group (the `run-<id>`
  name) with the agent as `job_type`.

**Check the pipeline first with the dummy agent** (no model server):

```bash
# locally: 2 tasks x 2 variations, 2 at a time
uv run launch_parallel_agents.py agent=dummy max_parallel=2 browsergym_env_args.max_steps=3 \
  'parallel_tasks.task_names=[add_call_mom_to_my_todo,message_bob_to_meet]' \
  'parallel_tasks.app_variations=[[],["apps/theme=dark"]]'

# on SLURM: the same sweep, one job per run
uv run launch_parallel_agents.py mode=slurm_cluster agent=dummy browsergym_env_args.max_steps=3 \
  logs_dir=/shared/$USER/logs/open_apps \
  slurm_sweep_launcher.slurm_account=... slurm_sweep_launcher.slurm_qos=... \
  slurm_sweep_launcher.slurm_partition=... \
  'parallel_tasks.task_names=[add_call_mom_to_my_todo,message_bob_to_meet]' \
  'parallel_tasks.app_variations=[[],["apps/theme=dark"]]'
```

The SLURM sweep prints the submitted job ids; submitit's logs are in
`<logs_dir>/run-<id>/slurm/`, and each run's `summary_info.json` is under
`<logs_dir>/run-<id>/<job_id>/`.

### 3. Check results

- SLURM log: `slurm-<jobid>.out` — confirm discovery selected the vLLM node and
  there are no "Connection error" messages.
- Per-run logs: `log_outputs/<stamp>/run-*.log` — confirm an action is produced.
- W&B: a run should appear in `open_apps_${USER}` (i.e. `open_apps_aaronsmulktis`)
  with the expected `group`/`job_type` and a logged `web_app_url`.
- All of a sweep's runs ranked by model, without W&B:
  `uv run -m open_apps.results_preview <logs_dir>` (see [Viewing Your Runs](results-preview.md)).
