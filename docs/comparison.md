# How OpenApps compares

OpenApps measures **how reliable an agent is when the app changes around it**. The task stays
the same while the theme, layout, language, content, pop-ups, device and goal phrasing vary,
and the reward comes from the apps' own state. This page places it among the other
environments for UI and tool-using agents, says where it is the right choice and where it is
not, and explains the three ways an agent can interact with it.

## At a glance

| | OpenApps | MiniWoB++ | WebShop | WebArena | OSWorld | AndroidWorld |
| --- | :---: | :---: | :---: | :---: | :---: | :---: |
| Runs on one CPU: no Docker, VM or emulator | ✅ | ✅ | ✅ | ❌ | ❌ | ❌ |
| Resets in seconds | ✅ | ✅ | ✅ | ❌ | ❌ | ➖ |
| Rewards computed from app state | ✅ | ✅ | ✅ | ➖ | ✅ | ✅ |
| Varies appearance, layout and language | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Tasks that span several apps | ✅ | ❌ | ❌ | ✅ | ✅ | ✅ |
| App logic you can read and change | ✅ | ✅ | ✅ | ➖ | ❌ | ❌ |
| Screenshot + pixel actions (computer use) | ✅ | ✅ | ➖ | ✅ | ✅ | ✅ |
| Accessibility tree / DOM | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| MCP server included | ✅ | ❌ | ❌ | ❌ | ❌ | ❌ |
| Real-world software | ❌ | ❌ | ❌ | ✅ | ✅ | ✅ |

<sub>✅ built in · ➖ partly · ❌ not built in, as far as we know at the time of writing (corrections welcome).</sub>

## In more detail

| | What the agent operates | Footprint | Reward from | Variation built in | Reset |
| --- | --- | --- | --- | --- | --- |
| **OpenApps** | 10 simulated everyday apps (todo, calendar, messenger, maps, code editor, files, contacts, passwords, bank, shop) | `uv sync`; one CPU, pure Python | app state (DB diff) | theme, layout, content, language, pop-ups, device, goal phrasing | drop and reseed SQLite: seconds |
| MiniWoB++ | synthetic single-page web widgets | browser only | per-task JS check | random instance per seed | instant |
| WebShop | one simulated shop | Python server and product index | match of the bought item's attributes | goal instances | instant |
| WebArena, VisualWebArena | self-hosted copies of real web apps (shop, forum, GitLab, maps, wiki) | Docker images per site, large disk | programmatic checks of DB or page, some answer matching | none (fixed sites) | container reset: minutes |
| WorkArena | enterprise software (ServiceNow) | a ServiceNow instance | instance state | task parameters | instance-level |
| OSWorld, Windows Agent Arena | a full desktop OS and its real applications | VMs | per-task evaluation scripts | none (fixed images) | VM snapshot restore |
| AndroidWorld | real Android apps | Android emulator | device and app state | randomized task parameters | emulator state reset |
| AppWorld | simulated day-to-day apps, **as APIs** (no UI) | Python | DB state via tests | task instances | instant |
| τ-bench | tool calls plus a simulated user (no UI) | Python and an LLM user | DB state | conversation | instant |
| Mind2Web | recorded traces on live websites (offline) | dataset | step-level match against the trace | none | n/a |

BrowserGym and AgentLab are not on this list because they are the *harness* many of these
plug into, OpenApps included: OpenApps registers its tasks as BrowserGym tasks and its agents
are AgentLab agents.

### What sets it apart

- **Variation is the experiment.** The other environments fix how an app looks and vary
  only the task. OpenApps renders the same task in thousands of versions of the app, and
  `launch_parallel_agents.py` sweeps the task × variation product. That yields a reliability
  number (success across versions) next to the peak number (success on the default
  version), and the paper's finding is that the two differ a lot.
- **Rewards you can read.** Each reward is a diff of the apps' state against a target
  state built in Python (`src/open_apps/tasks/tasks.py`), with documented normalizations
  (case and punctuation in strings, distance tolerance on map coordinates). It is never a
  judge model and never a screenshot comparison.
- **Light enough for training loops.** No Docker, VMs or emulators. A reset is a database
  reseed, so a laptop runs it and a cluster runs many copies side by side (each job gets its own ports).
- **Every rule is in the code.** The apps are FastHTML in this repository. When an agent
  fails, you can read exactly what the page did.
- **Cross-app tasks on one shared state.** A purchase charges the card in the bank and
  files a receipt in Files. A payment can save the payee to Contacts.

## SWOT

**Strengths**

- One-command setup on a CPU, reproducible from a seed, and resets in seconds.
- Controlled, composable variation across appearance, layout, content, language (English,
  German, Mandarin), adversarial pop-ups, device (phone to desktop) and goal phrasing.
- Ground-truth, state-based rewards with transparent logic, including cross-app tasks,
  answer tasks and act / clarify / stop abstention tasks.
- The same tasks and rewards through three interfaces: computer use, AXTree and MCP (below).
- A real harness around it: Hydra configs, SLURM sweeps and W&B logging.

**Weaknesses**

- The apps are simulated. They are simpler than GitLab, Magento or LibreOffice, so a
  success here is weaker evidence about real-world software than a success on WebArena or
  OSWorld.
- Browser only: no OS-level work, native file dialogs or desktop applications.
- A task that only *reads* an app (looks up a figure, then writes it elsewhere) is scored
  on the write alone.
- The task inventory is curated by hand: about 490 tasks across 10 task sets, multiplied by
  the variations.
- CC-BY-NC licensed, which rules out commercial use.

**Opportunities**

- RL and fine-tuning. Cheap resets plus unlimited variations make it a training
  environment, not only a benchmark.
- Environment-as-a-service. Over MCP, any agent framework or world-model trainer can use it
  without adopting BrowserGym.
- Robustness and safety research: adversarial pop-ups ("you have achieved your goal"),
  misleading content, and when to ask or stop (abstention).
- Studies of transfer from controlled variation to real apps, and new apps or variation
  axes contributed by the community.

**Threats**

- The realism critique: results that do not transfer to real software undercut the
  reliability claim. The variation axes have to keep tracking what real apps do.
- Saturation: frontier models may master the default versions quickly, which moves the
  signal into the variations, so those have to stay hard.
- Benchmark gravity. Heavier, more realistic suites already anchor leaderboards.
- Contamination: the tasks and app code are public, so they can end up in training data.
  Generated variations help, and fixed task lists don't.

## Three ways to interact

The apps, tasks and rewards are the same in every mode. What changes is what the agent sees
and how it acts.

| | Computer use | AXTree | MCP |
| --- | --- | --- | --- |
| **Agent sees** | screenshots | the accessibility tree as text (optionally with a screenshot) | screenshots, plus the cross-app state on request |
| **Agent acts with** | pixel coordinates: `mouse_click(375, 292)`, `keyboard_type('Call Mom')`, `scroll(0, 300)` | element ids: `click("42")`, `fill("17", "Call Mom")`, `select_option(...)` | MCP tool calls: `act("mouse_click(375, 292)")`, `reset()`, `get_reward()` |
| **Suits** | native computer-use models (UI-TARS, OpenCUA, Fara, Qwen-VL, GPT-5.5 computer use) | text-only LLMs, and grounding ablations | any MCP client: Claude Code, Cursor, your own harness, RL and world-model trainers |
| **Driven by** | BrowserGym + AgentLab (`launch_agent.py`) | BrowserGym + AgentLab (`launch_agent.py`) | the agent itself, through `python -m open_apps.mcp` |
| **Start with** | `agent=GPT-5.5-computer-use` | `agent=GPT-5.5-text-only` | `uv run python -m open_apps.mcp --app todo` |

### Computer use

The agent sees what a person sees and acts as a person does, at the pixel level. This is the
mode the paper's reliability results are about, and the hardest one, because the model has
to find each element in the image itself. Coordinates from models that use a different
resolution are rescaled by the per-model action parsers (`src/open_apps/agent/action_parsers/`).
`gemma-4-31B-coords.yaml` records a measured case where the problem was finding the element
(grounding), not scaling, and why rescaling could not fix it.

**Set-of-marks** sits between the two browser modes: the screenshot is annotated with element
ids, and the agent clicks an id instead of a coordinate (`save_som: true`, as in
`gemma-4-31B-computer-use`).

### AXTree

The agent reads the page's accessibility tree, the same structure screen readers use, and
acts on element ids. It needs no vision model, so it is the text-only baseline. Comparing
it with computer use on the same task and variation separates *understanding the task*
from *finding the element on screen*. `GPT-5.5-screen-and-text` gives the agent both. The
AXTree also changes with the variations, since a layout change moves elements in the tree
as well as on screen. The observation flags are `use_axtree`, `use_screenshot`, `use_som`
and `use_html`; see [Agents](agents.md#configuring-your-policy).

### MCP

MCP is an interface, not a third kind of observation. It removes the harness: OpenApps runs
as an MCP server (one app and one headless browser per process), and the agent drives the
episode with tool calls. It exposes the computer-use action space (BrowserGym's coordinate
and navigation actions), returns a screenshot and a JSON summary after every action, and
can return the structured state behind the reward. Use it when you already have an agent
loop (an IDE assistant, an RL trainer, a world-model data pipeline) and want OpenApps as the
environment inside it. See the
[MCP server README](https://github.com/facebookresearch/OpenApps/blob/main/src/open_apps/mcp/README.md).

### Which one?

- To measure a computer-use model as it would ship, use **computer use**.
- To tell perception apart from reasoning, run **AXTree** and **computer use** on the same
  sweep.
- To put OpenApps inside a loop you already have, use **MCP**.
