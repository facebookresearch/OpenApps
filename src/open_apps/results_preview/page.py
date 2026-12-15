"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.

The results page: one self-contained HTML file, served from memory.

The ``<openapps-leaderboard>`` element (``assets/leaderboard.js`` and
``assets/leaderboard.css``) renders the document :mod:`.document` builds: the
table of models, and a page per model routed by the URL hash
(``#model=<name>``). Script, styles, data and the halftone background are
inline as ``data:`` URLs, so the saved file opens from disk, fetches nothing
and keeps the model pages. The server (:func:`serve`) answers ``/`` (the page
with its save links), ``/results.html`` (the file to keep) and
``/results.pdf`` (rendered by Playwright's Chromium on first request), and
nothing else.
"""

from __future__ import annotations

import base64
import json
import os
import socket
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional, Sequence

from open_apps.results_preview.document import document
from open_apps.results_preview.halftone import tile_png
from open_apps.results_preview.runs import Results

DEFAULT_PORT = 8765
TITLE = "OpenApps Leaderboard · local preview"
ASSETS = Path(__file__).parent / "assets"
#: Where the page remembers a picked light/dark scheme (light by default).
SCHEME_KEY = "openapps-results-scheme"


def plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


#: Appended to the element's stylesheet: system fonts (Optimistic Display
#: where installed) and a translucent sheet so the halftone shows around it.
PAGE_CSS = """
:host {
  --sans: "Optimistic Display", -apple-system, ui-sans-serif, system-ui, sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji";
  --page: rgba(251, 250, 247, 0.82);
}
:host([data-scheme="dark"]) {
  --page: rgba(18, 19, 21, 0.84);
}
.olb {
  border: 1px solid var(--line-soft);
  -webkit-backdrop-filter: blur(1.5px);
  backdrop-filter: blur(1.5px);
}
"""

# The page around the element. The halftone tiles repeat on <html> (seamless,
# so the texture has no edge), and two fixed, viewport-sized glows on <body>
# break up the repeat. {placeholders} are filled by Page.html().
_PAGE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<script>
  // Light unless dark was picked with the toggle (remembered per browser).
  try {{ if (localStorage.getItem("{scheme_key}") === "dark") document.documentElement.classList.add("dark"); }} catch (e) {{}}
</script>
<style>
  :root {{ color-scheme: light; }}
  html.dark {{ color-scheme: dark; }}
  html {{ min-height: 100%; background: #f6f6f4 url("{tile_light}") repeat; image-rendering: pixelated; }}
  html.dark {{ background: #0f1012 url("{tile_dark}") repeat; }}
  body {{
    margin: 0; min-height: 100vh; box-sizing: border-box;
    padding: 1rem clamp(1rem, 4vw, 3rem) 2.5rem;
    background:
      radial-gradient(70vmax 50vmax at 10% -10%, rgba(255, 255, 255, 0.7), transparent 70%),
      radial-gradient(60vmax 60vmax at 110% 110%, rgba(255, 255, 255, 0.55), transparent 70%);
    background-attachment: fixed;
  }}
  html.dark body {{
    background:
      radial-gradient(70vmax 50vmax at 10% -10%, rgba(0, 0, 0, 0.55), transparent 70%),
      radial-gradient(60vmax 60vmax at 110% 110%, rgba(0, 0, 0, 0.45), transparent 70%);
    background-attachment: fixed;
  }}
  openapps-leaderboard {{ display: block; max-width: 1440px; margin: 0 auto; }}
  .bar {{
    max-width: 1440px; margin: 0 auto 0.5rem; display: flex; justify-content: flex-end; align-items: center; gap: 1rem;
    font: 13px/1.4 "Optimistic Display", -apple-system, ui-sans-serif, system-ui, sans-serif, "Apple Color Emoji", "Segoe UI Emoji", "Segoe UI Symbol", "Noto Color Emoji";
  }}
  .save {{ display: flex; gap: 1rem; }}
  .bar a, .scheme {{ color: #5f646c; text-decoration: none; border: 0; border-bottom: 1px dotted currentColor; background: none; padding: 0; font: inherit; cursor: pointer; }}
  .bar a:hover, .bar a:focus-visible, .scheme:hover, .scheme:focus-visible {{ color: #15171a; }}
  html.dark .bar a, html.dark .scheme {{ color: #9aa0a8; }}
  html.dark .bar a:hover, html.dark .bar a:focus-visible, html.dark .scheme:hover, html.dark .scheme:focus-visible {{ color: #eceef1; }}
  @media print {{ .bar {{ display: none; }} }}
</style>
</head>
<body>
<div class="bar">{toolbar}<button type="button" class="scheme" aria-pressed="false">Dark</button></div>
<script>
  // The element mirrors <html class="dark">, so toggling the class is enough.
  (() => {{
    const button = document.querySelector(".scheme"), root = document.documentElement;
    const sync = () => {{
      const dark = root.classList.contains("dark");
      button.textContent = dark ? "Light" : "Dark";
      button.setAttribute("aria-pressed", String(dark));
      button.setAttribute("aria-label", dark ? "Switch to light" : "Switch to dark");
    }};
    button.addEventListener("click", () => {{
      root.classList.toggle("dark");
      try {{ localStorage.setItem("{scheme_key}", root.classList.contains("dark") ? "dark" : "light"); }} catch (e) {{}}
      sync();
    }});
    sync();
  }})();
</script>
<openapps-leaderboard
  src="{data}"
  stylesheet="{css}"></openapps-leaderboard>
<script src="{js}"></script>
</body>
</html>
"""

# The two save links; only on the served page (a saved file has no server).
# PDF is rendered by the server; if it can't (no Chromium), the browser's own
# print dialog is the fallback, where "Save as PDF" is one click.
_TOOLBAR = """<nav class="save" aria-label="Save this page">
  <a href="/results.html" download="{name}.html">Save as HTML</a>
  <a href="/results.pdf" data-pdf>Save as PDF</a>
</nav>
<script>
  document.querySelector("[data-pdf]").addEventListener("click", async (event) => {{
    event.preventDefault();
    const link = event.currentTarget, label = link.textContent;
    link.textContent = "Rendering PDF…";
    try {{
      const response = await fetch(link.href);
      if (!response.ok) throw new Error(String(response.status));
      const url = URL.createObjectURL(await response.blob());
      const a = Object.assign(document.createElement("a"), {{ href: url, download: "{name}.pdf" }});
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10000);
    }} catch (e) {{
      window.print();  // no Chromium on the server: the browser's own "Save as PDF"
    }} finally {{
      link.textContent = label;
    }}
  }});
</script>
"""


def _data_url(mime: str, payload: bytes) -> str:
    return f"data:{mime};base64,{base64.b64encode(payload).decode()}"


class Page:
    """The page for one :class:`Results`, with one halftone texture drawn at
    construction, so the served page, its saved HTML and its PDF match.
    ``background_seed=None`` draws a new texture each run."""

    def __init__(
        self,
        results: Results,
        background_seed: Optional[int] = None,
        tba: Sequence[str] = (),
    ):
        self.results = results
        self.doc = document(results, tba)
        self._js = (ASSETS / "leaderboard.js").read_bytes()
        self._css = (ASSETS / "leaderboard.css").read_bytes() + PAGE_CSS.encode()
        self._tiles = {
            scheme: _data_url("image/png", tile_png(scheme, background_seed))
            for scheme in ("light", "dark")
        }
        self._pdf: Optional[bytes] = None
        self.name = "openapps-results-" + results.generated[:10]

    def html(self, toolbar: bool = False) -> str:
        data = json.dumps(self.doc, default=str, allow_nan=False).encode()
        return _PAGE.format(
            title=TITLE,
            tile_light=self._tiles["light"],
            tile_dark=self._tiles["dark"],
            toolbar=_TOOLBAR.format(name=self.name) if toolbar else "",
            scheme_key=SCHEME_KEY,
            data=_data_url("application/json", data),
            css=_data_url("text/css", self._css),
            js=_data_url("text/javascript", self._js),
        )

    def pdf(self) -> bytes:
        """One tall PDF page as wide as the screen layout, rendered by the
        Playwright Chromium BrowserGym already installs."""
        if self._pdf is None:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = pw.chromium.launch()
                try:
                    page = browser.new_page(
                        viewport={"width": 1440, "height": 900}, color_scheme="light"
                    )
                    page.set_content(self.html(), wait_until="load")
                    # The table, or the empty state: either means it rendered.
                    page.wait_for_function(
                        "() => document.querySelector('openapps-leaderboard')"
                        "?.shadowRoot?.querySelector('.board, .empty')",
                        timeout=20_000,
                    )
                    height = page.evaluate("document.documentElement.scrollHeight")
                    self._pdf = page.pdf(
                        width="1440px",
                        height=f"{height + 2}px",
                        print_background=True,
                        page_ranges="1",
                    )
                finally:
                    browser.close()
        return self._pdf

    def write(self, out: Path) -> Path:
        """``out`` as HTML, or as PDF when it ends in ``.pdf``."""
        out = Path(out)
        out.parent.mkdir(parents=True, exist_ok=True)
        if out.suffix.lower() == ".pdf":
            out.write_bytes(self.pdf())
        else:
            out.write_text(self.html(), encoding="utf-8")
        return out


# --- serving -------------------------------------------------------------------


def has_display() -> bool:
    return sys.platform in ("darwin", "win32") or bool(
        os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")
    )


def ssh_host() -> str:
    """The name a laptop reaches this machine by. A login node's own hostname
    is often an internal pod or node name, so ``$OPENAPPS_SSH_HOST`` (your ssh
    config alias for the cluster) wins when set."""
    return os.environ.get("OPENAPPS_SSH_HOST") or socket.gethostname()


def how_to_view(port: int) -> str:
    """What to run on a laptop to see a page served on this (remote) machine."""
    host = ssh_host()
    lines = [
        "No display here. From your laptop, forward the port and open the page:",
        f"  ssh -N -L {port}:localhost:{port} {host}",
        f"  open http://localhost:{port}/",
    ]
    if not os.environ.get("OPENAPPS_SSH_HOST"):
        lines.append(
            f"  ({host} is this machine's own name; set OPENAPPS_SSH_HOST to your "
            "ssh alias for it)"
        )
    return "\n".join(lines)


def make_server(
    page: Page, host: str = "127.0.0.1", port: int = DEFAULT_PORT
) -> ThreadingHTTPServer:
    """An HTTP server for ``page`` on ``port``, or the next free one."""
    lock = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: bytes, mime: str, filename: str = "") -> None:
            self.send_response(status)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:  # noqa: N802 -- http.server's naming
            route = self.path.split("?")[0]
            if route in ("/", "/index.html"):
                self._send(200, page.html(toolbar=True).encode(), "text/html; charset=utf-8")
            elif route == "/results.html":
                self._send(
                    200, page.html().encode(), "text/html; charset=utf-8", f"{page.name}.html"
                )
            elif route == "/results.pdf":
                try:
                    with lock:
                        body = page.pdf()
                except Exception as exc:  # noqa: BLE001 -- the page falls back to print
                    print(
                        f"PDF render failed ({type(exc).__name__}: {exc}); "
                        "the page falls back to the print dialog",
                        file=sys.stderr,
                    )
                    self._send(503, b"PDF rendering unavailable", "text/plain")
                    return
                self._send(200, body, "application/pdf", f"{page.name}.pdf")
            else:
                self._send(404, b"not found", "text/plain")

        def log_message(self, *args) -> None:  # quiet
            pass

    class Server(ThreadingHTTPServer):
        daemon_threads = True

    for candidate in [*range(port, port + 20), 0]:
        try:
            return Server((host, candidate), Handler)
        except OSError:
            continue
    raise OSError(f"no free port from {port}")


def serve(
    page: Page,
    host: str = "127.0.0.1",
    port: int = DEFAULT_PORT,
    open_browser: bool = True,
) -> None:
    """Serve ``page`` and open it (or say how to, without a display) until
    Ctrl-C. Nothing is written to disk."""
    server = make_server(page, host, port)
    shown = "localhost" if host in ("127.0.0.1", "0.0.0.0", "::") else host
    url = f"http://{shown}:{server.server_port}/"
    print(f"Results at {url}  (Ctrl-C to stop)")
    if not (open_browser and has_display() and webbrowser.open(url)):
        print(how_to_view(server.server_port))
    sys.stdout.flush()  # before blocking: under nohup or a pipe it is buffered
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
