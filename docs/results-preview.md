# Viewing your own runs locally

To see how your models compare, point the results preview at the directory your runs are in:
an ad-hoc leaderboard of your own runs, no W&B needed. It finds every run below it, however the sweeps are nested, and ranks one row per model by
task success across every task it ran:

```bash
uv run -m open_apps.results_preview                       # everything under log_outputs/
uv run -m open_apps.results_preview /checkpoint/$USER/logs/open_apps
uv run -m open_apps.results_preview sweep sweep-rerun     # several directories at once
uv run -m open_apps.results_preview log_outputs --agent 'Qwen*' --task 'todo_*'
```

While it works, a status line on stderr shows the step it is on: the scan, with the directories
and runs found so far, then a bar over reading the runs, with the time taken and an estimate of
what is left (then building the page, or rendering the PDF for `--out *.pdf`). It only draws in a
terminal, so piped or logged output stays clean.

The table ranks the models by success rate, with its 95% (Wilson) interval as a whisker, and
shows the mean steps of passed (*Steps ✓*) and failed (*Steps ✗*) episodes, total steps, the
episodes scored, the distinct tasks behind them and the mean tokens per episode. An *episode* is
one run of a task in one app variation with one seed, so a sweep of 37 tasks over several
variations scores 131 episodes of 37 tasks. Steps are split by outcome because a pooled mean
moves with the success rate: passed episodes stop early, failed ones often run to `max_steps`.
Column headers sort, and each says what it measures in a tooltip (on hover, keyboard focus, or
a tap on its *i*); *Success* switches between a percentage and 0–1. *Columns* picks the columns:
Rank, Model, Success, Steps ✓, Steps ✗ and Episodes show by default, while Total steps, Tasks
(the same for every model in a full sweep) and Tokens (missing for agents that do not report
them) start hidden. The choice is kept in the URL, so a shared link shows the same columns. Under the table, *Sweep command*
gives the `launch_parallel_agents.py` line each sweep was launched with, as typed (a key that
looks secret, such as `agent.api_key`, is shown as `REDACTED`), with the runs and models it
covers; runs from before sweeps recorded it, or from `launch_agent.py`, have none.

Models still to come are listed as faded *TBA* rows under the ranked ones, unranked and with no
numbers, until a model of that name has finished runs. A name matches a model by its display
name or its agent config, ignoring case. They come from three places:

- Each agent a recorded sweep command names (`agents=` or `agent=`) that has no runs yet, such as
  the second agent of a sweep whose jobs have not reached it.
- `--tba NAME` on the command (comma-separated or repeatable). With `--tba`, the page is built
  even when nothing has finished yet:

    ```bash
    uv run -m open_apps.results_preview /checkpoint/$USER/logs/open_apps --tba GLM-5.3-Flash-computer-use
    ```

- *+ Add model* under the table, folded until opened. The names you add are kept in that browser
  (per tab, in its local storage), not in the file, and each has a × to remove it.

Click a model for its page:

- **Totals**: success, mistakes (scored episodes that failed their check), steps (total, mean on
  passed and failed episodes, median) and the mean tokens (in + out) per episode.
- **Launch config**: the readable Configuration of its runs, then the Reproduce command(s), then
  the log directories the runs were read from.
- **Breakdown** by app and layout, theme, or device and viewport. A slice's *Mistakes* count
  (and the Mistakes total) opens Examples on that slice's first mistake, scrolled into view, with
  the slice's other mistakes tinted.
- **Examples**: every mistake and success (and errored run), each with its goal, how it ended
  (passed, ran out of steps, stopped, errored), its steps and tokens, its app variation and run
  directory. The list scrolls on its own, header pinned.
- **Action logs**: three runs of each app, drawn at random but the same on every build (seeded
  by the model's name), carry their action log: a table of each step's action, the agent's
  reasoning (cut after 800 characters) and any error the action hit. It is read from the run's
  `episode.json` when it has one, else from BrowserGym's `experiment.log`, so copy those too
  when you rsync logs off a cluster (the command the preview prints does).

The model pages are part of the same file (`#model=<name>` in the URL), so a link opens one and a
saved copy keeps them; the browser's Back button returns to the table.

## Reproduce and Configuration

**Reproduce** (folded until you open it) gives the `launch_parallel_agents.py` command that runs the model's runs again,
built from what their `config.yaml` files record: the agent config (`agent_config_name`), the
task names, each app variation's overrides, the seeds, `max_steps`, the device and the model
server's hostname. A Copy button puts it on the clipboard (where the browser does not allow
that, as for a saved file, it selects the text instead).

- If the runs came from different configurations (say two values of `max_steps`), there is one
  command per configuration, and the page says what differs.
- The launcher runs every task under every variation it is given. If the runs do not form one
  such grid, the tasks that ran the same variations share a command, so together the commands
  run exactly the runs' cells.
- If the run directory has Hydra's `.hydra/overrides.yaml`, its overrides are used verbatim.
- Older configs that do not record `agent_config_name` get the agent config in `config/agent/`
  with the same model name, and the page says so. If none matches, the command has an
  `AGENT_CONFIG` placeholder to fill in.

**Configuration**, above Reproduce, describes the same runs in words:

- *Agent*: the model, client (vLLM or an API), observation (screenshot, AXTree, HTML,
  set-of-marks), history, temperature, `max_tokens` and the coordinate grid or action parser.
- *Episodes*: max steps, what ends an episode and the device and viewport. The default is
  "task success or `report_infeasible`" unless the config sets `task_termination`.
- *Sweep*: tasks × variations and the seeds.
- *Code*: the git commit, when the config records one.

A value that differs across the runs reads "varies: a, b". A value a variation sets itself, such
as `device=phone`, shows as varying here but does not count as a separate configuration.

## The page

The preview writes nothing. It serves the page from memory and opens your browser. Two small
links on the page save it as a single self-contained HTML file (it opens from disk and fetches
nothing) or as a PDF. `--out results.html` or `--out results.pdf` writes the file and exits
instead of serving.

On a machine without a display, such as a cluster login node, it prints the `ssh -N -L` command
that brings the page to your laptop. Set `OPENAPPS_SSH_HOST` to the name your laptop uses for
that machine (the alias in your `~/.ssh/config`) and the command is ready to paste:

```bash
export OPENAPPS_SSH_HOST=my-cluster
uv run -m open_apps.results_preview /checkpoint/$USER/logs/open_apps
# No display here. From your laptop, forward the port and open the page:
#   ssh -N -L 8765:localhost:8765 my-cluster
#   open http://localhost:8765/
```

If it finds no runs, it says where it looked and how to get them there.

`launch_parallel_agents.py` opens the preview by itself when a local sweep run from a terminal
finishes. It covers the logs root's parent (`log_outputs/` by default), so the new runs are
ranked among the earlier ones. A SLURM sweep prints the command to run once its jobs finish.
`open_leaderboard=false` turns both off.

## What it reads

A run is a BrowserGym experiment directory. The preview reads two small files per run and
nothing else (plus Hydra's overrides, if saved):

- `summary_info.json` in the experiment directory. A run succeeded when `cum_reward >= 1.0`,
  the same rule as the launcher's W&B `success`. A run with `err_msg` set hit an
  infrastructure error (the web app or model server failed), not an agent failure. It is left
  out of the rate and listed under the model's *Errored* examples. `n_steps` gives the steps;
  `truncated` says an episode that did not succeed ran out of steps (otherwise it stopped
  itself, e.g. with `report_infeasible`). `stats.cum_input_tokens` + `stats.cum_output_tokens`
  give the tokens: the agent reports each step's usage and AgentLab sums it. Runs from before
  the agent reported usage, and agents that report none, show `—`.
- `config.yaml` in the job directory above it (written by the launcher). The model is the
  agent's `model_pretty_name`, falling back to `model_name`. It also gives the `task_name` with
  that task's goal and class (the app it is in), the sweep's `app_overrides` (the variation:
  theme, layout, content, device), the device and the seeds. Only the few top-level blocks the
  page shows, and the one task's entry, are parsed, once per file.
- `.hydra/overrides.yaml`, only if Hydra saved one beside the config.

An experiment directory without that pair (no `summary_info.json`, or no `config.yaml` above
it, as in a folder of episodes copied off a cluster) is read from its `episode.json` instead,
if it has one. That record carries its own identity: the model is `identity.agent_name`, with
the task, variation and seeds beside it. Success is its `cum_reward >= 1.0` as recorded at run
time (the preview never re-scores app states), an `error` termination or `err_msg` marks it
errored, and the tokens are its steps' `tokens_in` + `tokens_out`. These runs have no
*Reproduce* section, since there is no launcher config to rebuild the command from.

```bash
uv run -m open_apps.results_preview episodes/   # a folder of episode.json files
```

Re-runs of the same cell (agent, task, variation and seed) count once. An errored run loses to
one that did not error; otherwise the later run wins. So you can point it at a sweep together
with its re-run of the crashed jobs.

It is a quick look, not a benchmark. Nothing checks that the models ran the same tasks, so
compare the *Episodes* and *Tasks* columns as well as the rate.

## Copying runs from a cluster

A run directory is mostly screenshots and step pickles. To view cluster runs on a laptop, copy
only the files the preview reads (leaving out W&B's own `config.yaml` copies and the
app databases):

```bash
rsync -am --exclude='wandb/' --exclude='databases/' --include='*/' \
    --include='summary_info.json' --include='config.yaml' --include='overrides.yaml' \
    --exclude='*' \
    <cluster>:<logs>/ ./runs/
uv run -m open_apps.results_preview runs/
```
