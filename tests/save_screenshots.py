from __future__ import annotations

import argparse
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from hydra import compose, initialize_config_dir
from hydra.core.global_hydra import GlobalHydra
from killport import kill_ports
from omegaconf import DictConfig
from PIL import Image, ImageChops, ImageStat
from playwright.sync_api import TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

from open_apps.apps.availability import onlineshop_unavailable_reason
from open_apps.launcher import OpenAppsLauncher

TESTS_DIR = Path(__file__).resolve().parent
REPO_ROOT = TESTS_DIR.parent
DEFAULT_OUTPUT_DIR = TESTS_DIR / "generated_screenshots"
DEFAULT_REFERENCE_DIR = TESTS_DIR / "reference_screenshots"
DEFAULT_RUNTIME_DIR = DEFAULT_OUTPUT_DIR / ".runtime"
VIEWPORT = {"width": 1440, "height": 1100}
ROUTE_TIMEOUT_MS = 45_000


@dataclass(frozen=True)
class RouteSpec:
    name: str
    path: str
    selector: str
    full_page: bool = False


@dataclass(frozen=True)
class ComparisonResult:
    matches: bool
    summary: str
    mean_diff: float | None = None
    changed_ratio: float | None = None


ROUTES = (
    RouteSpec("start_page", "/", "#wrapper"),
    RouteSpec("todo", "/todo", "#todo-list, #todo-board, #todo-sections"),
    RouteSpec("calendar", "/calendar", ".calendar-table, .agenda-list"),
    RouteSpec("messages", "/messages", "main a[href^='/messages/'], main"),
    # An open conversation, not just the chat list. `split_inbox` and
    # `compact_list` both change the thread view, which the list route never
    # renders. Alice's thread is present in every content variation; threads
    # are keyed by handle, so this is her number, not her name.
    RouteSpec("messages_thread", "/messages/%2B15550100001/", "#chatlist"),
    RouteSpec("maps", "/maps", "#map"),
    RouteSpec("codeeditor", "/codeeditor/", "#editor"),
    RouteSpec("uilibrary", "/uilibrary", "#uilibrary"),
    # The atoms section is where the knobs live, so it is the page that
    # actually shows whether a theme repaints the components.
    RouteSpec("uilibrary_atoms", "/uilibrary/atoms", ".uilib-story"),
    RouteSpec("openbanking", "/openbanking", ".ob-card"),
    # The account detail page carries the summary figures and the ledger, so it
    # is where a theme or layout regression actually shows up.
    RouteSpec("openbanking_account", "/openbanking/accounts/0", ".ob-card"),
    # The card summary is a different layout from the deposit one -- card
    # graphic plus payment panel -- so it needs its own baseline.
    RouteSpec("openbanking_card", "/openbanking/accounts/2", ".ob-cardface"),
    # Savings has three statement months (Jun-Aug), so the list isn't a
    # single row.
    RouteSpec("openbanking_statements", "/openbanking/accounts/1/statements", ".ob-card"),
    # Send money, from Dana's Everyday Checking: the form, and the review for
    # someone new, which is the one that shows "Save to Contacts".
    RouteSpec("openbanking_send", "/openbanking/send?from=3", "#ob-send-form"),
    RouteSpec(
        "openbanking_send_review",
        "/openbanking/send/review?from=3&to=sam.ortiz%40example.com&amount=60&memo=Harness",
        "#ob-send-review",
    ),
    RouteSpec("onlineshop", "/onlineshop", "input[name='search_query']"),
    RouteSpec("onlineshop_electronics", "/onlineshop/category/electronics/1", ".card"),
    RouteSpec("onlineshop_apparel", "/onlineshop/category/apparel/1", ".card"),
    RouteSpec("onlineshop_search", "/onlineshop/search/coffee/1", ".card"),
    RouteSpec("files", "/files/Documents", "#files-content"),
    # Waits for pdf.js to finish drawing pages and the text layer.
    RouteSpec(
        "files_pdf",
        "/files/view/Documents/Visit%20Summary%202026-08-12.pdf",
        "#files-viewer[data-ready='1']",
    ),
    RouteSpec("files_trash", "/files/recently-deleted", "#files-content"),
    RouteSpec("contacts", "/contacts", "#ct-list"),
    # Alice (id 1) has a phone and an email, so the card shows both kinds of
    # handle row and their Copy pills.
    RouteSpec("contacts_detail", "/contacts/1", "#ct-detail"),
    RouteSpec("contacts_new", "/contacts/new", "#ct-form"),
    RouteSpec("passwords", "/passwords", "#pw-list"),
    # Netflix (id 1): a login with every field -- username, masked password,
    # website, notes -- and a favorite.
    RouteSpec("passwords_item", "/passwords/1", "#pw-detail"),
    RouteSpec("passwords_new", "/passwords/new?kind=login", "#pw-form"),
)


THEME_DIR = REPO_ROOT / "config" / "apps" / "theme"

CONTENT_APPS = (
    "start_page", "todo", "calendar", "messenger", "maps", "code_editor", "openbanking",
    "onlineshop", "ui_library", "files", "contacts", "passwords",
)

# Per-app structure variants worth a screenshot of their own. Themes are
# captured separately (one variation per stem) because they are global -- a
# layout is not, so it has to name its app.
LAYOUT_VARIATIONS = {
    "layout_kanban_board": ["apps/todo/layout=kanban_board"],
    "layout_todo_grouped_sections": ["apps/todo/layout=grouped_sections"],
    "layout_openbanking_card_list": ["apps/openbanking/layout=card_list"],
    "layout_openbanking_grouped_by_date": ["apps/openbanking/layout=grouped_by_date"],
    "layout_broken_logos": ["apps/start_page/layout=broken_logos"],
    "layout_clickable_logos": ["apps/start_page/layout=clickable_logos"],
    "layout_shop_grid": ["apps/onlineshop/layout=grid"],
    "layout_shop_compact_table": ["apps/onlineshop/layout=compact_table"],
    "layout_calendar_agenda_first": ["apps/calendar/layout=agenda_first"],
    "layout_calendar_sidebar_nav": ["apps/calendar/layout=sidebar_nav"],
    "layout_messenger_split_inbox": ["apps/messenger/layout=split_inbox"],
    "layout_messenger_compact_list": ["apps/messenger/layout=compact_list"],
    "layout_maps_sidebar_left": ["apps/maps/layout=sidebar_left"],
    "layout_maps_bottom_sheet": ["apps/maps/layout=bottom_sheet"],
    "layout_code_editor_sidebar_right": ["apps/code_editor/layout=sidebar_right"],
    "layout_code_editor_top_tree": ["apps/code_editor/layout=top_tree"],
    "layout_uilibrary_single_column": ["apps/ui_library/layout=single_column"],
    "layout_uilibrary_grid_gallery": ["apps/ui_library/layout=grid_gallery"],
    "layout_files_icons": ["apps/files/layout=icons"],
    "layout_contacts_list_detail": ["apps/contacts/layout=list_detail"],
    "layout_contacts_avatar_grid": ["apps/contacts/layout=avatar_grid"],
    "layout_passwords_list_detail": ["apps/passwords/layout=list_detail"],
}


def available_themes() -> list[str]:
    """Theme stems under ``config/apps/theme/``, default first."""
    stems = sorted(p.stem for p in THEME_DIR.glob("*.yaml"))
    return ["default"] + [stem for stem in stems if stem != "default"]


def build_variation_overrides() -> dict[str, list[str]]:
    variations = {
        "default": [],
        "german": [f"apps/{app_name}/content=german" for app_name in CONTENT_APPS],
        # Only the apps that ship a Mandarin pack: selecting one that does not
        # exist would fail the whole composition.
        "mandarin": [
            f"apps/{app_name}/content=mandarin"
            for app_name in CONTENT_APPS
            if (REPO_ROOT / "config" / "apps" / app_name / "content" / "mandarin.yaml").exists()
        ],
        "long_descriptions": [
            f"apps/{app_name}/content=long_descriptions" for app_name in CONTENT_APPS
        ],
        # The docs homepage shows the adversarial "you have achieved your goal"
        # pop-up over the start page.
        "popup_adversarial": ["apps/pop_ups=adversarial_descriptions"],
    }
    # One variation per shared theme, named `theme_<stem>`. A single
    # `apps/theme=` override reaches every app, which is what replaced the
    # per-app `appearance` groups.
    for theme in available_themes():
        variations[f"theme_{theme}"] = [f"apps/theme={theme}"]
        # The theme in each translated session too (`apps/language` switches
        # every app and the desktop shell): CJK glyphs and longer German
        # labels are where a theme's font and spacing tokens give way.
        for language in ("german", "mandarin"):
            variations[f"theme_{theme}_{language}"] = [
                f"apps/theme={theme}", f"apps/language={language}",
            ]  # fmt: skip
    for name, overrides in LAYOUT_VARIATIONS.items():
        variations[name] = list(overrides)
    return variations


def _viewport(value: str) -> dict[str, int]:
    """Parse a ``WxH`` viewport argument into Playwright's dict form."""
    try:
        width, height = (int(part) for part in value.lower().split("x", 1))
    except ValueError:
        raise argparse.ArgumentTypeError(
            f"expected WxH (e.g. 1280x800), got {value!r}"
        ) from None
    if width <= 0 or height <= 0:
        raise argparse.ArgumentTypeError(f"viewport must be positive, got {value!r}")
    return {"width": width, "height": height}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Launch OpenApps, save screenshots for selected variations, "
            "and compare them against tests/reference_screenshots when present."
        )
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=DEFAULT_OUTPUT_DIR,
        help="Directory where screenshots will be saved.",
    )
    parser.add_argument(
        "--reference-dir",
        type=Path,
        default=DEFAULT_REFERENCE_DIR,
        help="Directory containing reference screenshots.",
    )
    parser.add_argument(
        "--runtime-dir",
        type=Path,
        default=DEFAULT_RUNTIME_DIR,
        help="Directory used for launcher logs and temporary databases.",
    )
    parser.add_argument(
        "--variation",
        dest="variations",
        nargs="*",
        # Every `theme_*` and `layout_*` entry is selectable, but only the set
        # below is captured by default -- the rest exist so the docs gallery
        # can be regenerated with one command.
        choices=sorted(build_variation_overrides()),
        default=[
            "default",
            "theme_dark",
            "theme_challenging_font",
            "german",
            "long_descriptions",
        ],
        help="Variation names to capture.",
    )
    parser.add_argument(
        "--route",
        dest="route_names",
        nargs="*",
        choices=[route.name for route in ROUTES],
        default=None,
        help="Route names to capture. Defaults to all routes.",
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=ROUTE_TIMEOUT_MS,
        help="Per-page timeout in milliseconds.",
    )
    parser.add_argument(
        "--max-mean-diff",
        type=float,
        default=0.35,
        help="Maximum allowed mean per-channel image difference for a match.",
    )
    parser.add_argument(
        "--max-changed-ratio",
        type=float,
        default=0.0005,
        help="Maximum allowed fraction of changed pixels for a match.",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="Show the browser while capturing screenshots.",
    )
    parser.add_argument(
        "--viewport",
        type=_viewport,
        default=VIEWPORT,
        metavar="WxH",
        help=(
            "Capture viewport, e.g. 1280x800. Defaults to "
            f"{VIEWPORT['width']}x{VIEWPORT['height']}. Mainly useful with "
            "--headed: Playwright sizes the window to the viewport, and the "
            "default is taller than a laptop screen, so the top of the page "
            "ends up off-display with no way to scroll to it. Changing this "
            "changes the image dimensions, so a run that is going to be "
            "compared against tests/reference_screenshots should leave it "
            "alone."
        ),
    )
    return parser.parse_args()


def reset_hydra() -> None:
    if GlobalHydra.instance().is_initialized():
        GlobalHydra.instance().clear()


def compose_config(logs_dir: Path, overrides: list[str]) -> DictConfig:
    reset_hydra()
    with initialize_config_dir(version_base=None, config_dir=str(REPO_ROOT / "config")):
        return compose(
            config_name="config",
            overrides=[f"logs_dir={logs_dir}", "use_wandb=False", *overrides],
        )


def launch_variation(
    variation: str, runtime_dir: Path, overrides: list[str]
) -> tuple[OpenAppsLauncher, subprocess.Popen[bytes]]:
    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    config = compose_config(runtime_dir, overrides)
    launcher = OpenAppsLauncher(config)

    command = [
        "uv",
        "run",
        "launch.py",
        "--config-path",
        str(launcher.config_path.parent),
        "--config-name",
        launcher.config_path.name,
        "use_wandb=False",
        # This harness drives its own Playwright browser; launch.py must not
        # also pop one per variation.
        "headless=True",
    ]

    process = subprocess.Popen(
        command,
        cwd=REPO_ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    wait_for_server(launcher, process, variation)
    return launcher, process


def wait_for_server(
    launcher: OpenAppsLauncher,
    process: subprocess.Popen[bytes],
    variation: str,
    timeout_seconds: int = 120,
) -> None:
    deadline = time.time() + timeout_seconds
    while time.time() < deadline:
        if process.poll() is not None:
            output = read_process_output(process)
            raise RuntimeError(f"OpenApps exited early for {variation}.\n{output}")
        if launcher.is_app_running():
            return
        time.sleep(7)
    raise TimeoutError(f"Timed out waiting for OpenApps to start for {variation}.")


def stop_server(launcher: OpenAppsLauncher, process: subprocess.Popen[bytes]) -> None:
    try:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
    finally:
        try:
            kill_ports(ports=[launcher.web_app_port])
        except Exception:
            pass


def read_process_output(process: subprocess.Popen[bytes]) -> str:
    if process.stdout is None:
        return ""
    try:
        output = process.stdout.read()
    except Exception:
        return ""
    return output.decode("utf-8", errors="replace")


def route_url(base_url: str, route: RouteSpec) -> str:
    return f"{base_url.rstrip('/')}{route.path}"


def wait_for_page_ready(page, route: RouteSpec, timeout_ms: int) -> None:
    page.locator(route.selector).first.wait_for(state="attached", timeout=timeout_ms)

    for load_state in ("domcontentloaded", "load"):
        try:
            page.wait_for_load_state(load_state, timeout=min(timeout_ms, 10_000))
        except PlaywrightTimeoutError:
            pass

    wait_for_function(
        page,
        """
        () => document.readyState === "complete"
        """,
        timeout_ms,
    )
    wait_for_function(
        page,
        """
        () => !document.fonts || document.fonts.status === "loaded"
        """,
        timeout_ms,
        optional=True,
    )
    wait_for_function(
        page,
        """
        () => Array.from(document.images).every((img) => img.complete)
        """,
        timeout_ms,
        optional=True,
    )

    route_waiters = {
        "maps": """
            () => typeof window.L !== "undefined"
                && document.querySelector("#map") !== null
                && document.querySelector(".leaflet-pane, .leaflet-layer") !== null
        """,
        "codeeditor": """
            () => {
                const editor = document.getElementById("editor");
                return editor !== null
                    && (typeof window.CodeMirror === "undefined" || document.querySelector(".CodeMirror") !== null);
            }
        """,
        "onlineshop": """
            () => {
                const search = document.querySelector("input[name='search_query']");
                const cards = document.querySelectorAll(".card");
                return search !== null && cards.length > 0;
            }
        """,
    }
    route_waiter = route_waiters.get(route.name)
    if route_waiter:
        wait_for_function(page, route_waiter, min(timeout_ms, 15_000), optional=True)
    page.wait_for_timeout(1_000)


def wait_for_function(
    page, expression: str, timeout_ms: int, optional: bool = False
) -> None:
    try:
        page.wait_for_function(expression, timeout=timeout_ms)
    except PlaywrightTimeoutError:
        if not optional:
            raise


def capture_route(
    page, base_url: str, route: RouteSpec, target_path: Path, timeout_ms: int
) -> int:
    response = page.goto(
        route_url(base_url, route), wait_until="domcontentloaded", timeout=timeout_ms
    )
    if response is not None and response.status >= 400:
        return response.status

    wait_for_page_ready(page, route, timeout_ms)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(target_path), full_page=route.full_page)
    return response.status if response is not None else 200


def compare_images(
    actual_path: Path,
    reference_path: Path,
    diff_path: Path,
    max_mean_diff: float,
    max_changed_ratio: float,
) -> ComparisonResult:
    with (
        Image.open(actual_path) as actual_image,
        Image.open(reference_path) as reference_image,
    ):
        actual = actual_image.convert("RGBA")
        reference = reference_image.convert("RGBA")

        if actual.size != reference.size:
            return ComparisonResult(
                matches=False,
                summary=f"size mismatch: actual={actual.size}, reference={reference.size}",
            )

        diff = ImageChops.difference(actual, reference)
        if diff.getbbox() is None:
            if diff_path.exists():
                diff_path.unlink()
            return ComparisonResult(
                matches=True, summary="exact match", mean_diff=0.0, changed_ratio=0.0
            )

        stat = ImageStat.Stat(diff)
        mean_diff = sum(stat.mean) / len(stat.mean)
        alpha_threshold = 3
        changed_pixels = sum(
            1
            for pixel in diff.getdata()
            if max(pixel[:3]) > alpha_threshold or pixel[3] > alpha_threshold
        )
        changed_ratio = changed_pixels / float(actual.size[0] * actual.size[1])
        matches = mean_diff <= max_mean_diff and changed_ratio <= max_changed_ratio

        if matches:
            if diff_path.exists():
                diff_path.unlink()
        else:
            diff_path.parent.mkdir(parents=True, exist_ok=True)
            diff.convert("RGB").save(diff_path)

        return ComparisonResult(
            matches=matches,
            summary=(
                f"mean_diff={mean_diff:.4f}, " f"changed_ratio={changed_ratio:.6f}"
            ),
            mean_diff=mean_diff,
            changed_ratio=changed_ratio,
        )


def reference_root_exists(reference_dir: Path) -> bool:
    return reference_dir.exists() and any(reference_dir.rglob("*.png"))


def main() -> int:
    args = parse_args()
    output_dir = args.output_dir.resolve()
    runtime_dir = args.runtime_dir.resolve()
    reference_dir = args.reference_dir.resolve()

    output_dir.mkdir(parents=True, exist_ok=True)
    runtime_dir.mkdir(parents=True, exist_ok=True)

    variation_overrides = build_variation_overrides()
    compare_against_reference = reference_root_exists(reference_dir)

    selected_route_names = set(args.route_names) if args.route_names else None
    routes_to_capture = [
        route
        for route in ROUTES
        if selected_route_names is None or route.name in selected_route_names
    ]

    saved_paths: list[Path] = []
    skipped_routes: list[str] = []
    missing_references: list[Path] = []
    mismatches: list[str] = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=not args.headed)
        try:
            for variation in args.variations:
                launcher = None
                process = None
                context = None
                try:
                    print(f"Capturing variation: {variation}")
                    launcher, process = launch_variation(
                        variation,
                        runtime_dir / variation,
                        variation_overrides[variation],
                    )

                    context = browser.new_context(
                        viewport=args.viewport, device_scale_factor=1
                    )
                    page = context.new_page()

                    shop_unavailable = onlineshop_unavailable_reason(launcher.config.apps)
                    for route in routes_to_capture:
                        target_path = output_dir / variation / f"{route.name}.png"
                        print(f"  - {route.name}")
                        # Its routes are not registered, so waiting on its
                        # selector would only time out. Recorded as a skip.
                        if route.path.startswith("/onlineshop") and shop_unavailable:
                            skipped_routes.append(
                                f"{variation}/{route.name}: online shop not served ({shop_unavailable})"
                            )
                            continue
                        try:
                            status = capture_route(
                                page,
                                launcher.web_app_url,
                                route,
                                target_path,
                                args.timeout_ms,
                            )
                        except PlaywrightTimeoutError as exc:
                            skipped_routes.append(
                                f"{variation}/{route.name}: timeout while waiting for page rendering ({exc})"
                            )
                            continue
                        except Exception as exc:
                            skipped_routes.append(
                                f"{variation}/{route.name}: failed to capture screenshot ({exc})"
                            )
                            continue

                        if status >= 400:
                            skipped_routes.append(
                                f"{variation}/{route.name}: server responded with HTTP {status}"
                            )
                            continue

                        saved_paths.append(target_path)

                        if compare_against_reference:
                            reference_path = (
                                reference_dir / variation / f"{route.name}.png"
                            )
                            if not reference_path.exists():
                                missing_references.append(reference_path)
                                continue

                            diff_path = (
                                output_dir / "_diffs" / variation / f"{route.name}.png"
                            )
                            comparison = compare_images(
                                target_path,
                                reference_path,
                                diff_path,
                                args.max_mean_diff,
                                args.max_changed_ratio,
                            )
                            if not comparison.matches:
                                mismatches.append(
                                    f"{variation}/{route.name}: {comparison.summary}"
                                )

                finally:
                    if context is not None:
                        context.close()
                    if launcher is not None and process is not None:
                        stop_server(launcher, process)
        finally:
            browser.close()

    print(f"Saved {len(saved_paths)} screenshot(s) under {output_dir}.")

    if compare_against_reference:
        print(f"Compared screenshots against {reference_dir}.")
    else:
        print(f"No reference screenshots found in {reference_dir}; comparison skipped.")

    if skipped_routes:
        print("\nSkipped routes:")
        for skipped in skipped_routes:
            print(f"- {skipped}")

    if missing_references:
        # The reference set is deliberately small: every route at `default`,
        # plus a few exemplar routes per variation axis. Anything else is
        # captured for you to look at, not compared. tests/
        # test_reference_screenshots.py keeps `default` complete.
        print("\nNot in the reference set (saved, not compared):")
        for path in missing_references:
            print(f"- {path.relative_to(reference_dir)}")

    if mismatches:
        print("\nMismatched screenshots:")
        for mismatch in mismatches:
            print(f"- {mismatch}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
