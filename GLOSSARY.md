# Glossary

The words this project uses for its own things, one meaning each. Code, configs, docs and issues
should use the **Term**; the *aliases to avoid* are words that have been used for the same thing
and blur it with something else.

## The environment

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **OpenApps** | The environment: a set of local web apps an agent operates through a browser, served by one FastHTML server from a Hydra config. | the benchmark, the sim |
| **App** | One web app in the environment: Todo, Calendar, Messenger, Maps, Code Editor, Online Shop, OpenBanking, Files, Contacts, Passwords, UI Library. Each has its own config group under `config/apps/<app>/` and its own URL prefix. | site, page, module |
| **Start page** | The page every episode opens on: the desktop shell with the dock, or the tile gallery, depending on its layout. | home, launcher (the launcher is something else) |
| **Desktop shell** | The window chrome around every app: title bar, dock and desktop toolbar, configured by `config/apps/chrome/`. | frame, OS |
| **State** | The JSON snapshot of every app's data (todos, events, threads, saved places, files, ...) read from each app's `/<app>_all` endpoint. What a task is scored on. | database, DB (the databases are where state is stored, not the state) |
| **Seed data** | The data an app starts an episode with, from its content pack. | fixture, initial data, "seed" on its own (that is the random seed) |
| **Handle** | How a person is reached: a phone number or an email address, in one canonical spelling across Contacts, Messenger and OpenBanking. | contact, number, address |

## Variation

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **Variation** | One rendering of the environment, chosen by Hydra overrides of the app groups (`apps/theme=dark`, `apps/todo/layout=kanban_board`, ...). | perturbation (reserve for adversarial ones), config |
| **Theme** | A set of design tokens (colors, type, shape, spacing) shared by every app: `apps/theme=<name>`. Changes the look, never the structure or the data. | appearance, skin, style |
| **Layout** | One app's structural arrangement: `apps/<app>/layout=<name>`. Changes where things are, never the data. | view, template |
| **Content pack** | One app's data and UI strings: `apps/<app>/content=<name>` (`default`, `german`, `mandarin`, `misleading_descriptions`, ...). | content, dataset |
| **Language** | The content packs of every app at once, plus the desktop shell: `apps/language=german`. Goals stay English; tasks on translated items resolve the goal to the pack's wording. | locale, translation |
| **Pop-up** | A dialog over the apps, often adversarial: `apps/pop_ups=<name>`. | modal, overlay |
| **Device** | What the environment is rendered and driven on (desktop, laptop, tablet, phone): viewport, pointer and form factor. `device=phone`. | screen size, resolution |

## Tasks and scoring

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **Task** | One entry in a task set: a goal, the task class that scores it (`_target_`) and that class's parameters. Its key is its **task name**. | test, scenario, prompt |
| **Goal** | The instruction the agent is given, in natural language. | prompt, query, objective |
| **Goal variation** | A rewording of a task's goal in another style (casual, formal, with unrelated context), keyed `<task>__<style>_<n>`. Same target, different words. | paraphrase, phrasing variant |
| **Task set** | A YAML file of tasks under `config/tasks/`, selected with `tasks=<file>`. | task file, suite, benchmark |
| **Composite task** | A task made of sub-tasks that must all be satisfied, often across apps. | multi-step task, long-horizon task |
| **Target state** | The state a task expects once it is done, built from the initial state by the task class. | expected state, ground truth |
| **Task success** | The state reached the target: BrowserGym's reward is 1 (`cum_reward >= 1`). The only score on main. | pass, win, accuracy |
| **Answer task** | A task scored on the agent's reply (`send_msg_to_user`) instead of on state. | QA task |
| **Abstention task** | A task whose right outcome is to clarify or stop rather than act. | refusal task |

## Agents

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **Agent** | A model plus the prompt, observation and action setup it runs with, defined by one runnable file in `config/agent/`, selected with `agent=<name>`. | model (a model is one part of an agent), policy |
| **Agent config** | That file. Family bases (`Qwen3.6-VL-computer-use`, `native-tool-call-computer-use`) and fragments (`axtree-only`, `screenshot-only`) are configs that are not agents on their own. | |
| **Computer-use agent** | An agent that sees screenshots only and acts by mouse coordinates and keyboard. | vision agent, CUA |
| **Observation** | What the agent is shown each step: a screenshot, the accessibility tree (axtree), or both, plus its history. | input, context |
| **Action parser** | The code that turns a model's reply into environment actions, one per model family (`uitars`, `qwen3vl`, `fara`, `opencua`). | output parser |
| **Coordinate scale** | What an `(x, y)` in a model's reply means: viewport pixels, or a normalized grid such as 0-1000 (`coord_scale`). | resolution |
| **Native tool call** | An agent whose actions arrive through the model's own tool-call API (`tools=`), decoded by the server's tool-call parser. | function calling |
| **Hosted** / **self-hosted** | A model reached through a provider's API, or one served by vLLM on your own GPUs. | API model / local model |

## Running

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **Episode** | One agent attempt at one task in one variation: one BrowserGym experiment, ending on task success, `report_infeasible` or `max_steps`. | run (when meaning a single attempt), trial, rollout |
| **Step** | One observation and one action within an episode. | turn, move |
| **Sweep** | One launch of `launch_parallel_agents.py`: tasks × variations × agents, each combination one job. | experiment, campaign |
| **Job** | One sweep entry: one task, one variation, one agent, with its own web app, databases and logs dir. Runs one episode (or `repeats` of them). | worker, shard |
| **Run directory** | The `run-*` folder one sweep writes, holding a folder per job. | output dir |
| **Repeat** | Running the same job again with the seed fixed, to measure the agent's run-to-run variance (`parallel_tasks.repeats`). | seed (a repeat keeps the seed) |
| **Seed** | The integer that makes a run's randomness reproducible: `seed=` (default 233), which the launcher passes to Python's `random`. Anything else that draws random numbers, such as NumPy or PyTorch, should be seeded from it too. BrowserGym's `task_seed` is a separate setting, unused because the apps are deterministic. | `task_seed` (a separate BrowserGym setting) |
| **Mode** | Where a sweep runs: `mode=local` (this machine, `max_parallel` at a time) or `mode=slurm_cluster` (one SLURM job per sweep entry). | cluster, backend |

## Tooling

| Term | Definition | Aliases to avoid |
| --- | --- | --- |
| **Launcher** | `launch.py` (serve the apps), `launch_agent.py` (one episode) and `launch_parallel_agents.py` (a sweep). | runner |
| **Composer** | The docs page that builds a launch command from every option under `config/`. | config builder |
| **MCP server** | OpenApps served over the Model Context Protocol: reset, reconfigure and read state from any client. | API |

## Relationships

- A **sweep** is **tasks** × **variations** × **agents**; each combination is a **job**, and each job runs one **episode** per **repeat**.
- A **task** belongs to a **task set**, has one **goal** (and maybe **goal variations**), and is scored by comparing **state** with its **target state**.
- A **variation** sets any of: a **theme** (all apps), a **layout** per app, a **content pack** per app or a **language** (all apps), a **pop-up** and a **device**. Themes and layouts never change the **seed data**; content packs do.
- An **agent** is a model, an **observation** setup and an **action parser**; a **computer-use agent** observes screenshots only.

## Example dialogue

> **Dev:** Gemma failed `mark_water_plants_as_done` in German. Is the task broken there?
> **Maintainer:** Check the **content pack** first: the German **seed data** names the todo *Pflanzen gießen*, and the **task** resolves its English **goal** to that, so the **target state** is still reachable. If it isn't, that's a task bug.
> **Dev:** It is reachable. And dark mode?
> **Maintainer:** A **theme** never changes the data, only the look, so the same **target state** applies. Compare the two **episodes**' screenshots.
> **Dev:** Then it's the agent. I'll **repeat** the job before calling it.

## Flagged ambiguities

- **"Run"** has meant an episode, a job and a whole sweep. Say **episode**, **job** or **sweep**; *run directory* is the one fixed use.
- **"Seed"** is the random seed. The data an app starts with is **seed data**, never "seed" on its own.
- **"Model"** vs **agent**: the same model can be several agents (Gemma 4 31B with set-of-marks and with coordinates). Rank and report **agents**.
- **"Suite"** and **"benchmark"** are not things on main; a set of tasks is a **task set**.
- **"Variation"** is not **goal variation**: one changes the environment, the other the wording of a goal.
