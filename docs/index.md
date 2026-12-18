title: Start with OpenApps

> Building Blocks for Digital Agents Research

New to agents? See our [Intro to UI Agents](Intro to UI Agents.md). We take you through the installation and running your first agent step-by-step.

Why OpenApps? Evaluate and train multimodal agents to use apps like humans do (by clicking, typing, and scrolling):

✅ **Unlimited data** (for evaluating and training UI-agents): Configurable state and design to generate thousands of versions of each app

✅ **Lightweight**: runs on a single CPU (and Python-based); no Docker or OS emulators needed

✅ **Ground truth rewards**: task rewards are based on the underlying state and all app logic is transparent in Python

### Install

Install the conda alternative [uv](https://docs.astral.sh/uv/getting-started/) and clone the repo:

```bash
   git clone https://github.com/facebookresearch/OpenApps.git
```

Install dependencies:

```bash
   uv sync
```

For other installation options and online shop setup see [Installation](installation.md).

### Run OpenApps

```bash
uv run launch.py
```
![landing](images/landing.png)

For an overview, checkout our [video tutorial](https://www.youtube.com/watch?v=gzNW_LXE7OE).

### App variations
Each app can be modified with variables available in `config/apps`. You can override any of these via command line:

```bash
uv run launch.py 'apps.todo.init_todos=[["Call Mom", false]]'
```

OpenApps also comes with pre-defined variations that can affect the content and appearance of apps.

Appearance is split along two axes:

* **Theme** -- *look*: colors, typography, shape. One shared set of design
  tokens in `config/apps/theme/`, applied to **every** app at once.
* **Layout** -- *structure*: how an individual app arranges itself. Per-app,
  under `config/apps/<app>/layout/`.

#### Theme

/// tab | challenging font

    ::bash
    uv run launch.py apps/theme=challenging_font

![Challenging font theme](images/theme-challenging-font.png)
///
/// tab | dark theme

    ::bash
    uv run launch.py apps/theme=dark

![Dark theme](images/theme-dark.png)
///
/// tab | default

    ::bash
    uv run launch.py apps/theme=default

![Default theme](images/theme-default.png)

///

`apps/theme=` is one override that themes every app. To theme one app only,
leaving the rest on the global theme, set its own field:
`uv run launch.py apps.calendar.theme=dark`.

Shipped themes: `default`, `dark`, `mono`, `challenging_font`, `colorblind`,
`solarized`, `material`, `bootstrap`, `meta`, `meta_dark`, `vscode_dark`.
Adding one means adding a yaml file to `config/apps/theme/` -- no app code
changes.

Precedence, highest first:

| Source | Example | Beats |
| --- | --- | --- |
| per-app pin | `apps.calendar.theme=dark` | everything |
| global selection | `apps/theme=dark` | the app's own default |
| the app's own default | `theme_default:` in its `default.yaml` | nothing |
| `default` | -- | -- |

The middle two are the ones worth understanding. An app may declare a
`theme_default` -- the code editor's is `vscode_dark`, so `uv run launch.py`
opens on something that reads as a code editor. It applies *only* when no
theme was selected, so sweeping the axis still moves every app, including the
`apps/theme=default` cell the rest of the sweep is compared against. A
per-app `theme` pin is the opposite: it wins over the sweep, which is what you
want for dressing one app differently on purpose and not much else.

This is why the `apps/theme` group defaults to `null` in `config/config.yaml`
rather than to `default` -- "nothing was selected" has to be distinguishable
from "`default` was selected". A null group default is still bindable without
a `+`.

A theme file is a set of design tokens plus a small `assets` block:

```yaml
# config/apps/theme/dark.yaml
name: dark
tokens:
  color-bg: "#121212"       # -> --color-bg, consumed as var(--color-bg)
  color-primary: "#bb86fc"
  font-family: "'Inter', system-ui, sans-serif"
  radius: "4px"
assets:
  tone: dark                # apps map this onto their own non-CSS assets
  icon_set: bw
```

Every `tokens` entry becomes a CSS custom property. `assets` covers the
choices a CSS variable cannot reach -- the start page's raster icons, the
Leaflet tile layer, the CodeMirror stylesheet. The keys are deliberately
app-agnostic: the theme says `tone: dark` and each app picks its own dark
asset, so a theme file never has to know which apps exist.

Apps consume only the shared vocabulary in `config/apps/theme/default.yaml`.
There are no app-specific themes or tokens: a token only one theme defines is
undefined under every other, and a palette only one app reads would not restyle
with the rest of the environment.

One caveat worth knowing before adding a dark theme: Pico ships its own palette
in `--pico-*` properties and applies it to elements an app rarely restyles --
table cells, form fields and every heading. Tokens cannot reach those, so a
dark theme alone leaves a white ledger under a dark page. `openbanking` shows
the fix: it reads `assets.tone` to set Pico's `data-theme` on its page wrapper,
then re-points the handful of `--pico-*` properties its markup touches at its
own tokens.

#### Layout

```shell
uv run launch.py apps/todo/layout=kanban_board
uv run launch.py apps/maps/layout=sidebar_left
uv run launch.py apps/start_page/layout=gallery
```

A layout changes *structure* only -- where things sit on the page. Colors and
fonts stay with the theme, and routes, element ids and the `/<app>_all` state
endpoints are identical across layouts, so rewards are unaffected by the
layout in play. Every app has `default`, plus:

| App | Layouts | What changes |
| --- | --- | --- |
| `start_page` | `desktop` (default) | Toolbar and wallpaper, pinned apps in the dock; a home screen on a phone |
| | `gallery` | The original tile grid the paper's figures show |
| | `broken_logos` | Gallery with icons detached from their tiles |
| | `clickable_logos` | Gallery with tile logos as their own click targets |
| `todo` | `kanban_board` | Status columns of cards instead of one list |
| | `grouped_sections` | Two headed sections, Open and Completed; ticking moves a row between them |
| `calendar` | `agenda_first` | Lands on the agenda, not the month grid |
| | `sidebar_nav` | Month nav and view toggle become a left rail |
| `messenger` | `split_inbox` | Chat list stays beside the open thread |
| | `compact_list` | Dense avatar-less rows; flat messages, not bubbles |
| `maps` | `sidebar_left` | Search and Saved Locations left of the map |
| | `bottom_sheet` | Sidebar becomes a panel under the map |
| `code_editor` | `sidebar_right` | File tree right of the editor |
| | `top_tree` | File tree as a strip above the editor, no side column |
| `openbanking` | `card_list` | Ledger as stacked cards instead of a table |
| | `grouped_by_date` | Ledger rows grouped under a heading per posting date |
| `files` | `icons` | Folder contents as a grid of first-page thumbnails |
| | `folder_tabs` | Folders as a row of tabs above the toolbar; no side column |
| `contacts` | `list_detail` | One pane at a time: the list, then a contact on its own page |
| | `avatar_grid` | Contacts as a page-wide grid of avatar tiles; a card opens over it, as a panel from the right (the whole screen on a phone) |
| `passwords` | `list_detail` | One pane at a time: the vault list, then an item on its own page |
| `onlineshop` | `grid` | Product cards in a grid instead of rows |
| | `compact_table` | Dense, text-only product table |

The start page is the landing surface an agent sees first, so it carries the
most:

* **`desktop`** — the default. A toolbar (launcher, clock, weather, light/dark
  toggle) over a generated wallpaper. No icons on the desktop itself: pinned
  apps sit in the window chrome's dock along the bottom edge. On a phone it
  renders as a home screen instead; see [Devices](#devices).
* **`gallery`** — the original html5up tile grid: five coloured tiles under a
  "Welcome to OpenApps!" headline. Still a single override away, and it is what
  the paper's figures show.
* **`broken_logos`** / **`clickable_logos`** — variations *of the gallery*
  (they compose it), so selecting either also selects the tile grid.

Two pieces of desktop state are scoreable and served at `/desktop_all`: the
light/dark mode and the list of pinned app keys. `launcher_open` is
deliberately excluded — a task should not pass or fail on whether the agent
left a popover showing.

##### Pinning, and making the agent use the launcher

Every app is pinned by default (`pinned: all`), so each one has an icon in the
dock and the launcher is a convenience. The launcher only *tests*
anything once something the agent needs is behind it, and that is one
override — name the few to hide rather than re-listing the many to keep:

```bash
# OpenMessages is not in the dock; the route to it is the launcher menu
uv run launch_agent.py agent=dummy task_name=navigate_to_messenger \
    apps.start_page.desktop.unpinned=[messages]

# or sweep it as a variation axis
uv run launch_parallel_agents.py \
    'parallel_tasks.app_variations=[[],["apps.start_page.desktop.unpinned=[messages,maps]"]]'
```

`pinned` also takes an explicit list, and resolution always follows the app
inventory's order rather than the order you wrote — so "the third icon" means
the same thing however the override was typed. `all` expands to the apps that
actually render, so the online shop is not pinned while it is gated off, which
would otherwise put a key in `/desktop_all` with no tile on the page.

The phone home screen is the exception: it splits apps between a grid
(unpinned) and a dock (pinned), so `all` would dock everything and leave the
grid empty. It takes `pinned_by_variant.home_screen` instead. It is not the
composition for this experiment anyway — a phone's unpinned apps sit on the
grid in plain view, not behind the menu.

A layout carries structural knobs as well as a shape. `openbanking`'s
`visible_transactions` (default 4) is how many ledger rows show before the
"See more activity" toggle; the rest are one click away, so finding a figure
takes navigating the ledger rather than reading one screenshot. Set it to `0`
to put the whole ledger on screen:

```shell
uv run launch.py apps.openbanking.visible_transactions=0
```

The two axes compose, so structure can be varied independently of the palette:

```shell
uv run launch.py apps/todo/layout=kanban_board apps/theme=dark
```

#### Migrating from `appearance`

The `appearance` group these two replaced was removed: there are no
`config/apps/<app>/appearance/` directories and no app renders from one.
`apps/<app>/appearance=...` is a Hydra composition error, not a silent
no-op. Translate overrides as:

| Old override | New override |
| --- | --- |
| `apps/<app>/appearance=default` | `apps/theme=default` |
| `apps/<app>/appearance=dark_theme` | `apps/theme=dark` |
| `apps/<app>/appearance=black_and_white` | `apps/theme=mono` |
| `apps/<app>/appearance=challenging_font` | `apps/theme=challenging_font` |
| `apps/code_editor/appearance=colorblind_access` | `apps/theme=colorblind` |
| `apps/todo/appearance=kanban_board` | `apps/todo/layout=kanban_board` |
| `apps/start_page/appearance=broken_logos` | `apps/start_page/layout=broken_logos` |
| `apps/start_page/appearance=clickable_logos` | `apps/start_page/layout=clickable_logos` |

The theme rows are global, so the six per-app overrides the old dark variation
needed collapse to one `apps/theme=dark`. Two renderings shift slightly:
`mono` picks white-page/black-ink for every app, where the old
`black_and_white` variants disagreed on polarity (calendar inverted the page,
the rest did not), and `colorblind` is now available to all apps rather than
the code editor alone.

##### Reproducing the paper

The paper's variation grid is indexed by `appearance` stem names, and the two
axes above do not reproduce it pixel-for-pixel — see the shifts noted just
above. **To reproduce the numbers in
[the paper](https://arxiv.org/abs/2511.20766), use the `v1.0-paper` tag**, the
last tree with `appearance` intact:

```bash
git checkout v1.0-paper
uv run launch.py apps/todo/appearance=dark_theme
```

Theme and layout are the supported axes going forward; `v1.0-paper` is frozen
and gets no fixes.

One exception to the removal: the MCP `reconfigure` tool still accepts an
`appearance=` argument, translates it onto `theme`/`layout` per the table
above, and raises a `DeprecationWarning`. It exists so existing MCP clients
keep working for one release and will be removed — see the
[MCP reference](mcp-reference.md#deprecated-appearance).

#### Window chrome

Every page of every app is drawn as a desktop window: a **title bar** with
close / minimise / maximise controls, a **dock** of app shortcuts with their
names underneath, and a rendered **agent cursor**. None of it is drawn by the
apps; a response middleware on the web server injects it into each full page,
so the template-rendered apps (maps, the shop) get it too.

| Selection | Result |
| --- | --- |
| `apps/chrome=default` | macOS-style traffic lights, dock, glowing cursor |
| `apps/chrome=windows` | Windows-style caption buttons on the right |
| `apps/chrome=none` | no chrome — the pages exactly as the apps draw them |

The dock is the cross-app shortcut layer for long-horizon tasks: one click (or
`Alt+1`…`Alt+9`, advertised to the accessibility tree via
`aria-keyshortcuts`) to any app, `Alt+0` back to the desktop, and an
**All apps** panel listing everything. It shows the desktop's pinned apps by
default, so pinning on the desktop docks the app too.

The dock never covers an app. On app pages it stands on an opaque strip the
width of the window, and the page is padded by the same height, so a control
is either in view and clickable or out of view until scrolled up. A click
aimed at something on screen never lands on a dock icon. Full-height apps
(Messenger's threads, Contacts, Passwords, Files, the code editor, Maps) fit
above the dock as they first render. Only the desktop's wallpaper has the dock
floating over it.

```bash
uv run launch.py apps.chrome.dock.show=all              # every app, ignoring pins
uv run launch.py apps.chrome.dock.exclude=[messages]    # take one out of the dock
uv run launch.py apps.chrome.dock.labels=false          # bare icons: a visual-grounding probe
```

The cursor exists because Playwright teleports the real pointer and headless
Chromium never draws one. The rendered cursor eases from its last position to
each new one, so recordings show the agent's hand moving, and it persists
across page loads, so the screenshot after a click shows where the click
landed. It follows `fill()` into text fields too, and draws a ripple on
click. By default (`apps.chrome.cursor.show=auto`) it only appears in an
automated browser — agent runs, screenshot scripts, recordings — and never
over a person's own pointer. The glide finishes inside BrowserGym's 500 ms
post-action settle, so a screenshot never catches it mid-flight. Phones get no
cursor at all — a finger has no pointer to draw — unless `phone` is added back
to `apps.chrome.cursor.form_factors`.

None of this is scoreable: which apps are "running" and which windows are
maximized are transient UI that never reaches `get_current_state()`. It changes
the *observation*, not the reward. Compare against `apps/chrome=none` like any
other appearance axis.

#### Content

/// tab | german

    ::bash
    uv run launch.py apps/todo/content=german

![German todo list](images/content-german.png)
///
/// tab | long_descriptions

    ::bash
    uv run launch.py apps/onlineshop/content=long_descriptions

![Online shop with long descriptions](images/content-long-descriptions.png)
///
/// tab | pop-up

    ::bash
    uv run launch.py apps/pop_ups=adversarial_descriptions

![Adversarial pop-up](images/landing-popup.png)

///

Content is per app, so each override names the app it changes, e.g.
`uv run launch.py apps/calendar/content=german`.

##### Languages

Every app ships `german` and `mandarin` content packs beside the English
`default`. A pack declares its language with `content_language: german` (or
`mandarin`); a pack without it is English. That one key drives:

* the app's own UI strings, which live in its packs as flat `*_label` keys
  (English in `content/default.yaml`, overridden in `german.yaml` /
  `mandarin.yaml`);
* the strings every app shares (the back-to-apps link, window controls, the
  dock, the desktop toolbar), which live once in `SHARED` in
  `src/open_apps/i18n.py` instead of in eight packs;
* `<html lang>` (`en`, `de`, `zh-Hans`), so the browser picks CJK glyphs and the
  accessibility tree an agent reads names the language.

`apps/language` switches every app's pack at once. Use it
for a fully translated session; the desktop shell (toolbar, dock, window
chrome) follows the start page's pack, so it is translated too:

```shell
uv run launch.py apps/language=german          # default | german | mandarin
uv run launch_agent.py agent=dummy task_name=add_meeting_with_dennis apps/language=mandarin
```

A per-app override still wins (`apps/language=german
apps/todo/content=long_descriptions`), and one app alone is
`apps/<app>/content=german`. In a sweep, `apps/language=default,german,mandarin`
is a language axis with an English baseline cell. Pop-ups stay off:
`apps/pop_ups=german` adds a German pop-up, a separate variation.

Task goals stay English. Tasks whose target is a translated item (a todo
title, a calendar event, a bank ledger row) resolve the English goal name to the pack's wording,
so a task stays winnable in every language; `tests/test_*_i18n*.py` checks this
per app.

In code, `i18n.t("close_window", language, title=...)` returns a shared string,
`i18n.label(cfg, "save_label", "Save")` an app's own pack label with an
English fallback, `i18n.language_of(cfg)` a pack's language and
`i18n.shell_language(apps)` the session's. To add a shared string, add a key
to `SHARED` with all three languages (`tests/test_i18n.py` fails on a missing
one). To add a language, add it to `LANGUAGES` and `_HTML_LANG`, translate
every `SHARED` entry, and add a `<language>.yaml` pack per app.

You can see the specific variables for each defined in the individual apps.
For example, `config/apps/theme/dark.yaml` for the shared design tokens,
`config/apps/start_page/layout/broken_logos.yaml` for a per-app structure
variant, and `config/apps/maps/default.yaml` for behaviour (map zoom, tile
layer, route planning) that is neither.

#### Layout

Where *appearance* varies colours and fonts, *layout* varies page structure —
what elements exist and how they are arranged — so an agent cannot rely on a
fixed DOM. The full list is the [Layout table](#layout) above, and each app's
page under *Apps* describes its layouts; for example:

| App | Layouts |
| --- | --- |
| `todo` | `default`, `kanban_board` |
| `onlineshop` | `default` (one product per row), `grid` (card grid), `compact_table` (dense text-only table) |

```shell
uv run launch.py apps/onlineshop/layout=grid
uv run launch.py apps/todo/layout=kanban_board apps/onlineshop/layout=compact_table
```

These apps render from the shared design tokens rather than from an
`appearance` group, so their colours and fonts come from `apps/theme=` instead:

```shell
uv run launch.py apps/theme=solarized              # every app
uv run launch.py apps.onlineshop.theme=dark        # just the shop
```

Optional: to save screenshots of all apps with a specific variation for testing, we offer `tests/save_screenshots.py --variation default --output-dir outputs/2026-04-13/default/` to make this easy.

##### Generating more OpenBanking transactions

A bank ledger has to stay arithmetically coherent -- each row's `balance` is
the running balance after that posting, so a row appended to the end chains off
the oldest existing one. `openbanking-gen-txns` does that arithmetic and emits
seed YAML in the content files' own style:

```shell
# Preview three rows for the checking account
uv run openbanking-gen-txns --account "BUS COMPLETE CHK (...5555)" --count 3

# Write two small fee/interest rows into the card, in place
uv run openbanking-gen-txns --account 2043 --count 2 --max-amount 80 \
    --types Fee Interest --in-place
```

The same `--seed` always produces the same rows, and nothing is written to the
running database -- `/openbanking_all` has to stay byte-stable until an agent
sends money or buys something. `--types` and `--max-amount` are how you stay clear of the figures
`config/tasks/openbanking.yaml` reads off an account; re-run
`pytest tests/test_openbanking.py` afterwards, which checks those.

## Exposing OpenApps as an MCP server

Any agent that speaks [MCP](https://modelcontextprotocol.io/docs/getting-started/intro)
(Claude Code, Claude Desktop, Cursor, VS Code, Codex, your own harness) can use the apps as
an environment and score itself against every task set:

```bash
claude mcp add openapps -- uv run --directory /path/to/OpenApps python -m open_apps.mcp
```

- [OpenApps over MCP](mcp.md): the config for each client, debugging with the MCP
  Inspector, and a walkthrough of an episode.
- [MCP reference](mcp-reference.md): every tool and flag, the observation format, a minimal
  Python client, and the in-process `Session` API.

## Launch Agent

For agents to directly interact with apps, install: `playwright install chromium`.


Launch an agent to perform a task of *adding a meeting with Dennis to the calendar*:

/// tab | Random Click Agent

    ::bash
    uv run launch_agent.py agent=dummy task_name=add_meeting_with_dennis
///
/// tab | GPT-5.1 Agent

    ::bash
    # export OPENAI_API_KEY=""
    uv run launch_agent.py agent=GPT-5-1 task_name=add_meeting_with_dennis
///

You can specify the agent of your choice with the `agent=` argument. For example `agent=dummy` is a simple agent that clicks randomly on any buttons, great for exploration!

Learn more about launching with OpenAI, Claude, VLLM models, or specialized models such as UI-Tars in [agents guide](agents.md) and available tasks in our [task guide](tasks.md).

!!! info "Note:"
    To test the ability of a model to navigate the UI without simplified HTML, set: `agent.use_axtree=False`

To see the agent solving the task live:
```
uv run launch_agent.py browsergym_env_args.headless=False
```

<video poster="images/agent-demo-poster.jpg" autoplay muted loop playsinline
       style="display: block; width: 89.5%; margin: 2.5em auto 3.5em; border-radius: 7px;
              box-shadow: 0 0 0 1px rgba(0,0,0,.18), 0 .5px 1px rgba(0,0,0,.3), 0 9px 22px rgba(0,0,0,.45);">
  <source src="images/agent-demo.webm" type="video/webm">
  <source src="images/agent-demo.mp4" type="video/mp4">
  <a href="images/agent-demo.mp4">Watch the agent solve a task</a>
</video>

To record the full episode as a video instead:
```
uv run launch_agent.py agent=dummy record_video=True
```

Each episode is saved as `<time>_<task>_<agent>_<pass|fail>[_job<N>].webm`, at
the device's viewport size, with the window chrome and the agent cursor in
frame (the cursor is parked mid-screen until the agent's first move). The
original also stays in the experiment directory under `task_video/`.

Where it goes is `record_video_dir`, which defaults to `<logs_dir>/recordings`:

| Launched with | Recordings land in |
| --- | --- |
| `launch_agent.py` | `log_outputs/<run>/recordings/` |
| `launch_parallel_agents.py` (local) | `<sweep logs_dir>/recordings/` — one folder for every job |
| `launch_parallel_agents.py mode=slurm_cluster` | the same, on the cluster's shared `logs_dir` |
| `scripts/conduct.sh record_video=True` / `conduct_slurm.sh` | each run's own `logs_dir` (point them at one folder with `record_video_dir=`) |

The destination is resolved once, in the process you launched, and handed to
every job as an absolute path. A relative `record_video_dir=videos` therefore
means `./videos` from where you ran the command, even for SLURM jobs that
start on a compute node in another directory. Set an absolute path to collect
recordings across launches:

```
uv run launch_parallel_agents.py mode=slurm_cluster record_video=True \
    record_video_dir=/path/on/shared/storage/recordings
```

With `use_wandb=True` each video is also logged to its run as
`episode_video`, which is usually the easiest way to watch cluster episodes
from a laptop.

### Devices

The device is a variation axis of its own, alongside theme, layout, content and
pop-ups. `config/device/` ships four:

| `device=` | Viewport | Form factor | Input | User agent |
| --- | --- | --- | --- | --- |
| `desktop` (default) | 1920×1080 | desktop | mouse | Chromium's own |
| `laptop` | 1280×800 | desktop | mouse | Chromium's own |
| `tablet` | 820×1180 | tablet | touch, no hover | Chrome, Android tablet |
| `phone` | 390×844 | phone | touch, no hover | Chrome, Android phone |

```bash
uv run launch.py +experiment=phone                      # browse the phone build
uv run launch_agent.py agent=dummy +experiment=phone    # run an agent on it
uv run launch_agent.py agent=dummy device=tablet        # just the device
```

The mobile devices set a matching UA because `is_mobile` alone leaves Chromium
announcing itself as desktop Chrome — touch input, phone width, desktop
browser, which is a contradiction anything UA-sniffing would see. They claim
Chrome rather than iOS Safari because the engine really is Blink, and the
version is pinned so a rendering does not change because the month did.
Opt out with `device.user_agent=null`, or set your own.

One setting moves two things:

* **the browser** — `browsergym_env_args.task_kwargs.screen_resolution` is
  `${device.viewport}`, and `open_apps.agent.env_args.DeviceEnvArgs` forwards
  `is_mobile`, `has_touch`, `device_scale_factor` and `user_agent` to the
  Playwright context. On a phone or tablet the page gets a real mobile visual
  viewport and a coarse pointer, so `@media (hover: none)` and
  `(pointer: coarse)` match and hover-only affordances correctly disappear;
* **the apps** — the node is mirrored to `apps.device`, so a server-rendered
  layout can pick a composition for the form factor rather than only reflowing
  to the width.

The start page's desktop shell does exactly that. On a phone or tablet it
renders a home screen: status bar, wordmark widget, a scrollable icon grid of
the apps that are **not** pinned, and a dock holding at most four that are.
There is no launcher menu — an app is on the home screen or in the dock — and
over an app the chrome's dock shows the same four plus Home, with no window
title bar. Pinning moves an app into the dock, where pinning on a desktop
moves it into the desktop's dock. The routes,
the test ids and `/desktop_all` are the same on both, so a task written against
one scores unchanged on the other; what differs is what the agent can see and
how far it has to travel. Which composition a form factor gets is config, not
code:

```bash
# the control condition: the desktop composition, in a phone-sized window
uv run launch.py +experiment=phone apps.start_page.desktop.variants.phone=shell
# a different dock size (the phone default is 4)
uv run launch.py +experiment=phone apps.start_page.desktop.dock_size_by_variant.home_screen=3
```

Adding a device is a file in `config/device/`; a form factor with no variant of
its own falls back to the desktop composition rather than to a blank page.

#### The preview window

`uv run launch.py` opens a browser on the apps once they answer, so "run it and
look at it" is one command rather than two plus copying a URL out of the log.
It is a Playwright Chromium, not the system browser, and it is handed the same
`config/device/` emulation the agent path gets — viewport, `is_mobile`,
`has_touch`, `device_scale_factor`, `user_agent`:

```bash
uv run launch.py                    # 1920×1080 desktop window, or your whole screen if smaller
uv run launch.py device=phone       # 390×844, touch pointer, phone UA
uv run launch.py headless=True      # serve only, open nothing
```

The window never outgrows your screen. A desktop or laptop device opens as a
real browser window at the device size, clamped to the screen, and from there
it resizes, maximises and scrolls like any other — the layout reflows to the
window. A phone or tablet keeps its emulated width and gives up height if it
has to, so the composition is the one an agent sees and the rest is a scroll
away. When the window is smaller than the device, the log says so.

`webbrowser.open` is not used because it can neither size a window nor make
`@media (hover: none)` match, so `launch.py device=phone` would have opened a
desktop-width page and the phone layout you asked to look at would not have
been the thing on screen.

It never opens for an agent run. `launch_agent.py` and
`launch_parallel_agents.py` re-invoke `launch.py` with `headless=True`, and so
does `tests/save_screenshots.py` — all three bring their own browser, and a
second window fighting for focus mid-episode is not something an eval needs.

Nothing here is fatal: with Playwright missing, its Chromium not installed, or
no display available, this falls back to the system browser and finally to
printing the URL. Serving the apps is the job; opening a window is a
convenience.

!!! warning "Keep `device_scale_factor` at 1"
    Screenshots are captured in *device* pixels and actions are dispatched in
    *CSS* pixels, and nothing in between divides by the ratio — the agent's
    coordinate space comes straight from the screenshot's shape. At scale 2 a
    grounded click lands at twice the intended offset. Every shipped device
    keeps it at 1, retina or not.

### Logs

By default, information about the number of steps an agent took, task success, etc. will be shown in the terminal:

```
...
Experiment results
exp_dir: /Users/m...
n_steps: 10
cum_reward: 0.0
stats.cum_agent_elapsed: 0.0017838478088378906
stats.max_agent_elapsed: 0.0002570152282714844
...
```

All logs are stored `log_outputs` will contain information about each run

![](https://raw.githubusercontent.com/wandb/assets/main/wandb-github-badge-gradient.svg)
You can also enable logging to weights and biases by logging into your account and setting the flag: `use_wandb=True`.



##### Files, statements and receipts

Files is one store shared by every app (`open_apps.files_store`), so every
run serves it: a config without it (`~apps/files`) is refused at launch.

* the bank's Statements page saves PDFs to `Statements/<account> — <Month YYYY>.pdf`;
* the shop writes `Receipts/OpenShop order <id>.pdf` on checkout and for seeded orders;
* `Code/` *is* the code editor's workspace. It is left out of `/files_all`, so
  `/codeeditor_all` stays the only state for code files.

Seeded documents are committed files (`src/open_apps/apps/files_app/seed/`,
named by each content pack's `source`), copied in on every launch and reset.
Statements and receipts are drawn by `open_apps.pdf_writer` when they are
saved (deterministic: the same ledger or order gives the same bytes). PDFs
are read with the vendored pdf.js, so their text is in the accessibility tree
once a document is open -- not in the thumbnails. Recently Deleted keeps items for 30 days counted from the pinned
date (`apps.files.today`, the bank's `as_of_date`), and never empties itself.

`/files_all` lists every file and trashed item by path, size and sha256, and is
compared exactly: "lease 2026.pdf" is not "Lease 2026.pdf".

File tasks are their own set, outside `all_tasks`:

```shell
uv run launch_agent.py agent=dummy tasks=files task_name=restore_w2_draft
```

##### Contacts, handles and names

Names live in the Contacts app and nowhere else. Every other app reaches a
person by a *handle* -- a phone number in E.164 (`+15550100001`) or a
lowercased email -- and asks Contacts what to call them. The messenger stores
handles only, so `/messages_all` looks like this:

```json
[{"handle": "+15550100001",
  "messages": [["Hello Yann, ...", "+15550100001", "Sep 16, 10:00PM"],
               ["Absolutely, Alice! ...", "you", "Sep 17, 09:32AM"]]}]
```

Renaming, adding or deleting a contact changes what a thread is *called*,
never messenger state. A number with no contact renders as the formatted
number with a "Not in your contacts" banner; the default seed has one, from
`+1 (555) 014-2290`.

Message tasks still name people (`to: Bob`). The name is resolved against the
contacts slice of the initial state: a handle or `group:` key first, then an
exact display name, then a unique first name -- so the decoy "Bob Smith" in the
misleading packs does not make `to: Bob` ambiguous. A name matching several
contacts, or none, raises when the target is built.

Contact tasks are their own set, outside `all_tasks`:

```shell
uv run launch_agent.py agent=dummy tasks=contacts task_name=save_unknown_sender_as_jordan_lee
```

##### Passwords

OpenPasswords (`/passwords`) is a password manager in the style of 1Password
or Dashlane: one vault ("Personal") with logins, Wi-Fi networks and secure
notes, a category sidebar, search, favourites, and a Recently Deleted bin that
only empties when an item is deleted permanently. Passwords stay masked until
Reveal is clicked, and usernames, passwords and websites have Copy pills. All seeded secrets are
synthetic, and every website is on `.example`, which never resolves.

It is in the all-apps launcher but not in the dock: the start page's
`pinned: all` skips apps whose inventory entry says `pinned_by_default: false`.
Dock it for a run with `apps.start_page.apps.passwords.pinned_by_default=true`,
or with the pin button beside it in the launcher.

`/passwords_all` serves the vault as `{"items": [...]}`, and the agent's
`goto` refuses it like every other state endpoint, and `/environment_variables`
leaves the seeded vault out of the config it serves. Passwords, usernames and
a secure note's text are compared exactly ("Harbor-Light-42!" is not
"harborlight42"); titles, websites and a login's notes compare loosely, like
any other text.

Password tasks are their own set, outside `all_tasks`:

```shell
uv run launch_agent.py agent=dummy tasks=passwords task_name=change_netflix_password
```

## Launch Agent(s) Across Multiple Tasks
> launch thousands of app variations to study agent behaviors in parallel

`launch_parallel_agents.py` is the one entry point for running many episodes,
on this machine or on SLURM. A sweep is task files × agents × app variations ×
tasks × repeats, and each run is launched in an isolated deployment of
OpenApps: its own web app, port window, logs and databases.

```
uv run launch_parallel_agents.py agent=dummy
```

runs every task in `parallel_tasks.task_names` in every app variation, as
defined in `config_parallel_tasks.yaml`:

```yaml
parallel_tasks:
  _target_: open_apps.tasks.parallel_tasks.AppVariationParallelTasksConfig
  task_names:
    - add_meeting_with_dennis
    - add_call_mom_to_my_todo
    - save_paris_to_my_favorite_places
  app_variations:
    - ["apps/start_page/content=default", "apps/calendar/content=german"]
    - [
        "apps/theme=dark",
      ]
  repeats: 1
```

Edit that file, or override any of it on the command line. Each deployment can
have a different theme (global), plus layout and content per app, and each task
runs in an isolated environment for reproducible results.

### Choosing tasks, agents and repeats

```
# every task in two files, with two agents
uv run launch_parallel_agents.py tasks=original_tasks.yaml,longer_horizon.yaml \
    agents=dummy,GPT-5.5-computer-use

# twelve goals in every app, each under every theme, language and layout
uv run launch_parallel_agents.py agents=dummy,GPT-5.5-computer-use tasks=default_tasks \
    variations=each_axis

# a subset of tasks, in two variations, each run three times
uv run launch_parallel_agents.py agent=dummy \
    'parallel_tasks.task_names=[add_call_mom_to_my_todo,message_bob_to_meet]' \
    'parallel_tasks.app_variations=[[],["apps/theme=dark"]]' \
    parallel_tasks.repeats=3
```

| Option | Effect |
| --- | --- |
| `tasks=a.yaml,b.yaml` | Task files to sweep (`.yaml` optional). The same task name in two files is two runs. |
| `agents=a,b` | Agents to sweep. Not combinable with `agent=...` or `--multirun`. |
| `parallel_tasks.task_names=[x,y]` | A subset of tasks across the files; `all` for every task in the selected files. |
| `parallel_tasks.app_variations=[...]` | App variations; each inner list is one variation's overrides (`[]` is the default apps). |
| `themes=a,b` | One app variation per theme, every app on it: shorthand for `parallel_tasks.app_variations=[["apps/theme=a"],["apps/theme=b"]]`. |
| `variations=each_axis` | A named set of app variations from `config/variations/`. `each_axis` is the baseline plus every other theme, language and layout, one change at a time (9 variations). |
| `parallel_tasks.repeats=N` | Every run N times with the seed fixed. The environment is identical across repeats, so the spread in results is the agent's own run-to-run variance. |

To run **every** task in the loaded tasks config rather than a hand-picked
list, set `task_names` to `all`. It expands to all task names in the selected
`tasks=` group, so it composes with any tasks file:

```
uv run launch_parallel_agents.py agent=dummy tasks=longer_horizon parallel_tasks.task_names=all
```

`config/tasks/default_tasks.yaml` holds twelve distinct goals for each of
eleven apps (132), and `variations=each_axis` runs every one of them on the
baseline (default theme, English, each app's default layout) and then once
per other theme, language and set of alternate layouts, changing one thing
at a time: 9 runs per goal, 1,188 per agent. Axes are not crossed (there is
no German run in the dark theme), so each variation's rate moves with that
change alone.

`variations=each_axis_phone` is the same nine cells on a phone (`device=phone`
added to each), run as a second sweep beside the desktop one so every cell has
a desktop and a phone rate.

### Running locally

By default (`mode=local`) runs go one at a time in the launcher's own process,
streaming to the terminal. `max_parallel=N` runs N at once instead, each in its
own process:

```
uv run launch_parallel_agents.py agents=GPT-5.5-computer-use max_parallel=4
```

- Each run's output, including its web app's and the browser's, goes to
  `<logs_dir>/run-<id>/<job_id>/run.log`; the terminal shows one line per
  finished run and a summary at the end.
- A failed run does not stop the others. The launcher exits non-zero if any
  failed.
- **Ctrl-C stops the sweep**: queued runs never start, and running ones stop
  their web apps and exit (Ctrl-C again kills them at once). The launcher
  exits with status 130, or 143 on `kill`.
- A web app never outlives its run. Each one watches the run that started it
  and stops itself once that run is gone, however it went (`kill -9`, the OOM
  killer, a second Ctrl-C), so no server is left holding a port.

Each run has its own web app and browser, so size `max_parallel` to the
machine's cores and memory.

### Running on SLURM

!!! info "Note:"
    Set the account, QOS, partition and a `logs_dir` on storage the compute nodes share, in `config/mode/slurm_cluster.yaml` or on the command line.

`mode=slurm_cluster` submits the same sweep through submitit, one CPU job per
run, with the `slurm_sweep_launcher` settings:

```
uv run launch_parallel_agents.py mode=slurm_cluster agent=dummy use_wandb=True
```

For a self-hosted model, `agent.hostname=auto` finds the node serving it among
your running SLURM jobs (`agent.hostname=<node>` pins one). The vLLM serve job
and the discovery details are in [Agents: launch a sweep](agents.md#2b-or-launch-a-sweep):

```
uv run launch_parallel_agents.py mode=slurm_cluster \
    agents=gemma-4-31B-computer-use agent.hostname=auto tasks=longer_horizon.yaml
```

Or run a local sweep inside one CPU allocation, `max_parallel` at a time:
`srun ... uv run launch_parallel_agents.py mode=local max_parallel=8 ...`.

### Comparing a sweep's models: the results preview

When a local sweep finishes it opens a leaderboard of every model's runs, one
row per model ranked by task success, with each model's runs per task and
variation and the command that reproduces them. A SLURM sweep prints the
command to open it once its jobs finish, and you can point it at any logs:

```
uv run -m open_apps.results_preview log_outputs
```

No W&B account needed. See [Viewing Your Runs](results-preview.md) for what it
reads, how re-runs count, and sharing a page.

### Tracking a sweep in W&B

With `use_wandb=True`, every run in a sweep joins one W&B group, named after
the sweep's `run-<id>` directory (the launcher prints it as `W&B group: ...`),
and each run's `job_type` is its agent. Group by `job_type` in a W&B report to
compare agents across one sweep. `wandb.group=...` and `wandb.job_type=...` on
the command line override either.

### Running across goal variations

Every task ships with **goal variations** — the same task with the goal reworded
in a different style. Styles are `casual`, `formal`, and `unrelated_context`
(the instruction wrapped in unrelated chit-chat), with 9 variations per task.
They live in `config/tasks/user_goal_variations.yaml`, keyed
`<original_task>__<style>_<n>` (e.g. `add_meeting_with_dennis__formal_1`), and
each one preserves the original task's reward — only the `goal` wording differs
and a `goal_style` field records the style.

To run agents across **all** tasks and their goal variations in parallel, use
the dedicated config, which lists every task name swept over a single default
app variation:

```
uv run launch_parallel_agents.py \
  --config-name=config_parallel_tasks_across_goal_variations mode=slurm_cluster
```

Drop `mode=slurm_cluster` to run the jobs on this machine instead (add
`max_parallel=N` to run N at once). This expands to one isolated job per goal
phrasing, letting you measure how robust an agent is to how the same task is
worded.

### Serving the model for a local sweep: `serve`

`serve=vllm` starts a vLLM server for the sweep's self-hosted agent on this machine
(bound to `127.0.0.1`, on a free port), points every job at it, and stops it when the
sweep ends. With `max_parallel` it makes a whole benchmark of one self-hosted model a
single command on a GPU node:

```
uv run launch_parallel_agents.py serve=vllm max_parallel=8 agent=UI-TARS-1.5-7B \
  'parallel_tasks.task_names=all'
# on SLURM, one GPU job per model:
sbatch --gpus-per-node=1 --wrap "uv run launch_parallel_agents.py serve=vllm max_parallel=8 agent=UI-TARS-1.5-7B ..."
```

vLLM batches the concurrent jobs' requests, so 8 is a good start on one GPU.
`config/serve/vllm.yaml` has the settings (the `vllm` binary, tensor parallelism,
extra flags, startup timeout); by default the binary is `$VLLM_VENV/bin/vllm`
(`~/venvs/vllm`), else `vllm` on `PATH`. `serve` is local-only: for a
`mode=slurm_cluster` sweep, start the server with `scripts/serve_vllm.sbatch` and
pass `agent.hostname=auto`.

### Comparing your runs

Once a sweep finishes, rank every model it ran (and any earlier runs beside it) by task success:

```bash
uv run -m open_apps.results_preview                    # everything under log_outputs/
uv run -m open_apps.results_preview /checkpoint/$USER/logs/open_apps
uv run -m open_apps.results_preview --out results.html # a self-contained file to share
```

Each row is one model: success rate with its 95% interval, episodes, tasks, errored runs, steps
and tokens. A model's page breaks it down per task and app variation and gives the command that
reproduces its runs. A local sweep opens the page by itself (`open_leaderboard=false` turns that
off); a SLURM sweep prints the command. On a cluster login node it prints the `ssh -N -L` line
that brings the page to your laptop. [Viewing your runs](results-preview.md) covers the rest:
filters, what it reads, how re-runs count, and copying runs off a cluster.

## Testing

Run all tests via:

```python
uv run -m pytest tests/
```

## Attribution

Our apps are built on top of several excellent frameworks:

- FastHTML [framework](https://github.com/AnswerDotAI/fasthtml) and [examples](https://github.com/AnswerDotAI/fasthtml-example) which allowed us to build fully functional apps in Python, the language most familiar to AI researchers.
- [Browser Gym](https://github.com/ServiceNow/BrowserGym/blob/main/LICENSE) and [AgentLab](https://github.com/ServiceNow/AgentLab/blob/main/LICENSE):
- [Open Street Maps](https://www.openstreetmap.org/copyright): for our Maps apps.
- (for the online shop) [WebShop](https://github.com/princeton-nlp/WebShop/blob/master/LICENSE.md), developed by Princeton University: our shop is a rewrite, and its catalog is converted from WebShop's item dump.

Some icons are have been designed using resources from Flaticon.com


Our work is licensed under CC-BY-NC, please refer to the [LICENSE](https://github.com/facebookresearch/OpenApps/blob/main/LICENSE) file in the top level directory.
Copyright © Meta Platforms, Inc. See the [Terms of Use](https://opensource.fb.com/legal/terms/) and [Privacy Policy](https://opensource.fb.com/legal/privacy/) for this project.
