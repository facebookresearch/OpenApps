# OpenApps MCP server

Run OpenApps as an **environment-as-a-service** over the
[Model Context Protocol](https://modelcontextprotocol.io): reset the apps,
drive the UI with pixel actions, read screenshots, and score tasks — from a
world-model trainer, a UI agent, an eval harness, or interactively.

One process serves **one app + one browser** (FastHTML server in a thread +
an async Playwright Chromium). Spawn N processes for N parallel envs.

**Adding it to Claude Code, Claude Desktop, Cursor, VS Code or Codex:** see
[docs/mcp.md](../../../docs/mcp.md) ([on the site](https://facebookresearch.github.io/OpenApps/mcp/)).
In short:

```bash
claude mcp add openapps -- uv run --directory /path/to/OpenApps python -m open_apps.mcp --app todo
```

## Setup

```bash
uv sync                            # installs mcp, playwright, etc.
uv run playwright install chromium # one-time: download the browser
```

## Launch

```bash
# stdio (a local client spawns this as a subprocess)
uv run python -m open_apps.mcp --app todo

# HTTP / SSE (remote or multiple clients connect to a running server)
uv run python -m open_apps.mcp --app todo --transport http --host 127.0.0.1 --port 8000

# on a phone: 390x844, touch pointer, and the apps rendered for that form factor
uv run python -m open_apps.mcp --app todo --device phone
```

Flags: `--app` (default `todo`; any key in `registry.APP_URL_PATHS`: `todo`,
`calendar`, `messages`, `map`, `codeeditor`, `files`, `openbanking`, `contacts`,
`passwords`, `uilibrary`, `onlineshop`). Every app is served; `--app` picks the
landing page and the app `reconfigure`'s `layout`/`content` apply to. The shop
is refused when it is not served (see `open_apps.apps.availability`).
`--transport {stdio,http,sse}` (default `stdio`), `--host`, `--port`,
`--device {desktop,laptop,tablet,phone}` (default: a 1024x640 desktop window).

`--device` is one setting for two things: it sizes the Playwright context and
sets its input model (`is_mobile`, `has_touch`), *and* it is passed to the app
server as a Hydra override, so the pages render for that device rather than
being a desktop layout in a narrow window. See `config/device/`.

`__main__` publishes those flags as `OPENAPPS_APP`, `OPENAPPS_MCP_HOST` and
`OPENAPPS_MCP_PORT` before importing the server, which is where `server.py`
reads them (defaults `todo`, `127.0.0.1`, `8000`). Because it writes them
unconditionally, the flags always win over anything already in the environment —
set these variables only when embedding `open_apps.mcp.server` directly rather
than launching via `python -m`.

On startup you'll see the apps initialize ("Setting environment for ...");
the server is then ready for tool calls.

## Tools

| Tool | Description |
| --- | --- |
| `reset(seed=None)` | Reset all apps + reload the page → first observation. |
| `act(action, with_reward=True)` | Run a BrowserGym action string → observation. `send_msg_to_user(text)` / `report_infeasible(reason)` reply in the chat instead of touching the page. |
| `observe()` | Current observation without acting. |
| `screenshot()` | Current screenshot (PNG). |
| `get_state()` | Structured cross-app state (the JSON behind reward). |
| `describe_actions()` | The action grammar accepted by `act`. |
| `list_task_groups()` | Task sets under `config/tasks/` (`all_tasks`, `files`, `openbanking`, ...). |
| `list_tasks(app=None, group=None)` | Task keys from every set or one `group`; `app` keeps those that touch it. |
| `load_task(key)` | Bind a task for scoring; returns its goal. Call `reset` after. |
| `get_reward()` | Reward for the bound task (1.0 if complete, else 0.0), scored as BrowserGym scores it. |
| `set_goal(goal)` | Free-form goal, no automatic scoring. |
| `reconfigure(theme, layout, content, seed, extras, appearance)` | Live variant/seed change. `theme` is the shared global design-token theme; `layout` and `content` are per-app. `appearance` is deprecated — see below. |
| `list_apps()` | App keys actually registered this process. |
| `list_variants(app, group)` | Variant stems for a group (`theme`/`layout`/`content`). |
| `app_url(app=None)` | Absolute URL of an app's landing page. |

### Deprecated: `appearance`

`reconfigure` used to take a per-app `appearance` stem. That group was split
into a shared `theme` (look) and a per-app `layout` (structure). The parameter
still exists so existing clients keep binding, and is translated:

| `appearance=` | becomes |
| --- | --- |
| `default` | `theme="default"` |
| `dark_theme` | `theme="dark"` |
| `black_and_white` | `theme="mono"` |
| `challenging_font` | `theme="challenging_font"` |
| `colorblind_access` | `theme="colorblind"` |
| `kanban_board` | `layout="kanban_board"` |
| `broken_logos` | `layout="broken_logos"` |
| `clickable_logos` | `layout="clickable_logos"` |

Each call raises a `DeprecationWarning`; passing `appearance` together with a
`theme`/`layout` it disagrees with raises `ValueError` rather than silently
picking one. `list_variants(app, "appearance")` raises too — the group's
directory is gone, and the missing-dir fallback would otherwise answer
`["default"]` and quietly drop every variation from a sweep. Two renderings
shift slightly under the new axes (`mono` polarity, `colorblind` scope); the
[docs](https://facebookresearch.github.io/OpenApps/) migration table has the
detail. `appearance` will be removed in a later release.

**Actions** are BrowserGym action strings (full-resolution pixels):

```text
mouse_click(375, 292)        keyboard_type('Call Mom')      keyboard_press('Enter')
scroll(0, 300)               mouse_drag_and_drop(10, 20, 200, 40)
mouse_dblclick(120, 80)      goto('/calendar')              noop(300)
```

Call `describe_actions()` for the full list. An **observation** comes back as a
screenshot (PNG image content) plus a JSON blob:
`{url, reward, done, step_count, action_desc, error}`.

**Tasks** come from every set under `config/tasks/`, not just the paper's
`all_tasks`; keys are unique across the sets. Which app a task touches is
`open_apps.task_apps.task_apps`, shared with the Config Composer. Answer and
abstention tasks are scored on the chat: `act("send_msg_to_user('...')")` answers
or asks, and `act("report_infeasible('...')")` gives up. Scoring goes through
`open_apps.tasks.scoring.score`, the same function BrowserGym's
`OpenAppsTask.validate` calls, so `done` is true once a reply is in, even a
wrong one.

## Minimal client

```python
import asyncio, json
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


def meta(result):  # the JSON text block in an observation
    txt = [c.text for c in result.content if getattr(c, "type", None) == "text"]
    return json.loads(txt[0]) if txt else {}


async def main():
    params = StdioServerParameters(
        command="python", args=["-m", "open_apps.mcp", "--app", "todo"]
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as s:
            await s.initialize()

            await s.call_tool("reset", {})
            await s.call_tool("load_task", {"key": "add_call_mom_to_my_todo"})

            # Drive the UI: click the "New Todo" field, type, submit.
            # (In practice you'd read the screenshot to choose coordinates.)
            await s.call_tool("act", {"action": "mouse_click(465, 91)"})
            await s.call_tool("act", {"action": "keyboard_type('Call Mom')"})
            obs = await s.call_tool("act", {"action": "keyboard_press('Enter')"})
            print("after add:", meta(obs))  # reward -> 1.0


asyncio.run(main())
```

For HTTP, swap the transport:

```python
from mcp.client.streamable_http import streamablehttp_client
async with streamablehttp_client("http://127.0.0.1:8000/mcp") as (read, write, _):
    async with ClientSession(read, write) as s:
        ...
```

## In-process (no MCP)

`Session` is usable directly — handy for tests:

```python
import asyncio
from open_apps.mcp import Session

async def main():
    s = Session("todo")
    await s.start()
    obs = await s.reset()
    obs = await s.act("mouse_click(465, 91)")
    await s.close()

asyncio.run(main())
```

## Notes

- **One Session per process.** The FastHTML app + Playwright are process
  singletons; run multiple server processes for parallel environments.
- **uvloop / Python < 3.12.** The server forces plain-asyncio uvicorn and
  restores a subprocess-capable event-loop policy before launching the
  browser, so the Playwright driver spawns correctly even when uvloop is
  installed.
