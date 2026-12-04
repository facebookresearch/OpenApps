# OpenApps MCP server

OpenApps as an environment over the [Model Context Protocol](https://modelcontextprotocol.io):
reset the apps, drive them with pixel actions, read screenshots, and score any task.

```bash
uv run python -m open_apps.mcp            # stdio; --help lists the flags
claude mcp add openapps -- uv run --directory /path/to/OpenApps python -m open_apps.mcp
```

The docs live on the site:

- [OpenApps over MCP](https://facebookresearch.github.io/OpenApps/mcp/)
  ([source](../../../docs/mcp.md)): adding the server to Claude Code, Claude Desktop, Cursor,
  VS Code, Codex or your own client, debugging with the MCP Inspector, and running an episode.
- [MCP reference](https://facebookresearch.github.io/OpenApps/mcp-reference/)
  ([source](../../../docs/mcp-reference.md)): every tool and flag, the observation format, a
  minimal client, and the in-process `Session` API.

Layout: `server.py` (MCP tools, the only module that imports the SDK), `session.py`
(browser + actions + scoring), `appserver.py` (the FastHTML server and live Hydra config,
browser-free), `actions.py` (the action grammar), `registry.py` (app keys, URLs, variants).
