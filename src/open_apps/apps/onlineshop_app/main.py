"""
Copyright (c) Meta Platforms, Inc. and affiliates.
All rights reserved.
This source code is licensed under the license found in the
LICENSE file in the root directory of this source tree.
"""
"""The OpenApps online shop.

A rewrite of the original port of Princeton's WebShop (Yao et al., 2022). The
previous implementation needed a native search index and a product dataset
pulled from Google Drive at install time, neither of which is
reachable on an offline eval node, so the app shipped disabled.

What replaced it:

* **Catalog** -- seeded from ``config/apps/onlineshop/content/*.yaml`` like
  every other app, so ``content`` becomes a real variation axis (german,
  long_descriptions, adversarial_descriptions, ...) instead of a fixed scrape.
* **Search** -- SQLite FTS5 with its built-in ``bm25()`` ranking, at no
  dependency cost: FTS5 is compiled into the ``sqlite3`` module in every
  supported interpreter here.
* **Persistence** -- one SQLite file of ordinary relational tables. The old
  code kept the cart in memory and mirrored it to ``cart.json`` /
  ``orders.json``, keying order lines by a *stringified Python tuple*
  (``"('B07YPYJ32Z', '{}')"``) that had to be round-tripped through
  ``ast.literal_eval``. Nothing consumed that shape, so the rewrite uses plain
  tables other apps can read directly.
* **Rendering** -- FastHTML against the shared design tokens, matching todo,
  so ``apps/theme=`` and ``apps/onlineshop/layout=`` both apply here.

The scoring surface is ``/onlineshop_all``, which returns the cart and the
order history as plain JSON for ``open_apps.state.get_current_state``.

Every order also has a PDF receipt in the shared file store
(``Receipts/OpenShop order <order_id>.pdf``): written at checkout, and at seed
time for the seeded history. The receipt is rendered from the order row alone
-- no clock -- so a seeded receipt is byte-identical on every launch, and the
Orders page serves the same bytes from the same row.
"""
import functools
import json
import re
import threading
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import quote

from fasthtml.common import *
# Svg/Rect/Text are not re-exported by fasthtml.common.
from fasthtml.svg import Circle, G, Path, Rect, Svg
from starlette.concurrency import run_in_threadpool

from open_apps import files_store
from open_apps import i18n
from open_apps.apps.availability import require_files
from open_apps.apps.onlineshop_app import receipts
from open_apps.apps.shop_catalog import shop_products
from open_apps.apps.start_page.helper import create_logo_header
from open_apps.frontend import local_hdrs
from open_apps.theme import theme_asset, theme_style


# --------------------------------------------------------------------------
# Tables
# --------------------------------------------------------------------------
#
# `breadcrumb`, `bullets` and `options` are JSON-encoded because SQLite has no
# array type and a normalised `product_options` table would buy nothing: the
# options of a product are only ever read as a whole, never queried across
# products. `CartItem.options` and `OrderItem.options` store the *chosen*
# values, canonicalised by `_options_key` so that "the same product with the
# same options" is one row regardless of key order.


@dataclass
class Product:
    sku: str
    title: str
    price: float
    category: str
    rating: float
    description: str
    breadcrumb: str
    bullets: str
    options: str
    # JSON list of image URLs from the source catalog. Only rendered when
    # `apps.onlineshop.product_images=hotlink`; stored regardless so the mode
    # can be flipped without re-importing.
    images: str


@dataclass
class CartItem:
    id: int
    sku: str
    options: str
    quantity: int
    selected: bool


@dataclass
class Order:
    order_id: str
    name: str
    address: str
    date: str
    status: str
    total: float
    # Last four of the card that paid, or "" when the run has the card check
    # off. Recorded so a task can assert *which* card an order went on without
    # having to read it back out of the bank's ledger.
    card_last4: str = ""


@dataclass
class OrderItem:
    id: int
    order_id: str
    sku: str
    options: str
    quantity: int
    unit_price: float


app, rt = fast_app(default_hdrs=False, hdrs=local_hdrs())
logo_title_container = None

db = None
products = None
cart_items = None
orders = None
order_items = None

# One SQLite connection, so one request at a time.
#
# `db` is a single APSW connection shared by every request, and the server
# runs sync handlers in a threadpool. Two requests touching it at once failed
# with APSW's `ThreadingViolationError` -- a 500 on a page, or on the
# `/onlineshop_all` probe the reward is read from -- and a checkout's writes
# (charge, order, its lines, the cart rows it consumes, the receipt) could
# interleave with a state read or with a second checkout, so a probe saw an
# order before its lines and a double-submitted form bought the cart twice.
#
# A lock rather than a connection per request: the shop has one shopper and
# millisecond queries, so serialising costs nothing measurable, while separate
# connections would still need the read-modify-write paths (merging a cart
# line, checking out) made atomic by hand -- and a checkout also writes the
# bank's database and the Files store, which no SQLite transaction here spans.
# Reentrant so a handler can call helpers that take it too; `set_environment`
# takes it so a reset never re-seeds under a request in flight.
_db_lock = threading.RLock()


def _serialized(handler):
    """Run a sync route handler holding :data:`_db_lock`.

    Everything a handler reads is fetched while it builds its FT tree, before
    it returns, so the rendering FastHTML does afterwards needs no lock.
    """
    @functools.wraps(handler)
    def locked(*args, **kwargs):
        with _db_lock:
            return handler(*args, **kwargs)
    return locked


# Static, theme-agnostic component styles. All colors/fonts are design tokens
# resolved per-request via `theme_style()`, so this block never needs
# rebuilding when the theme or app config changes.
styles = Style("""
    /* Page frame. Pico paints <html> itself, so without this the canvas
       below short content stays white under a dark theme. */
    html, body { background-color: var(--color-bg); }
    body {
        font-family: var(--font-family);
        font-size: var(--font-size-base);
        color: var(--color-fg);
    }
    /* Bridge Pico's own variables onto the theme tokens inside the app, as
       todo does, so headings, form fields and focus rings stop using Pico's
       fixed palette. `--font-size-sm` and `--color-primary-hover` are newer
       tokens; the fallbacks keep themes that predate them rendering. */
    .shop-page {
        --shop-sm: var(--font-size-sm, 14px);
        --pico-color: var(--color-fg);
        --pico-muted-color: var(--color-muted);
        --pico-h1-color: var(--color-fg);
        --pico-h2-color: var(--color-fg);
        --pico-h3-color: var(--color-fg);
        --pico-h4-color: var(--color-fg);
        --pico-font-family: var(--font-family);
        --pico-border-radius: var(--radius);
        --pico-primary: var(--color-primary);
        --pico-primary-background: var(--color-primary);
        --pico-primary-border: var(--color-primary);
        --pico-primary-focus: color-mix(in srgb, var(--color-primary) 35%, transparent);
        --pico-form-element-background-color: var(--color-bg);
        --pico-form-element-selected-background-color: var(--color-bg);
        --pico-form-element-border-color: var(--color-border);
        --pico-form-element-color: var(--color-fg);
        --pico-form-element-placeholder-color: var(--color-muted);
        --pico-form-element-active-background-color: var(--color-bg);
        --pico-form-element-active-border-color: var(--color-primary);
        --pico-form-element-focus-color: color-mix(in srgb, var(--color-primary) 35%, transparent);
        /* Pico's controls are sized for a marketing form (~62px tall); a
           store's search field, selects and quantity boxes are compact. */
        --pico-form-element-spacing-vertical: calc(var(--space) * 0.875);
        --pico-form-element-spacing-horizontal: calc(var(--space) * 1.5);
        max-width: 1200px;
        margin: 0 auto;
        padding: calc(var(--space) * 3) calc(var(--space) * 3) calc(var(--space) * 4);
        color: var(--color-fg);
    }
    .shop-page h1, .shop-page h2, .shop-page h3 {
        font-family: var(--font-heading);
        color: var(--color-fg);
    }
    /* Links read as text, as product titles do in a real store; Pico would
       otherwise paint every one of them in the primary colour. */
    .shop-page :where(a:not([role="button"]):not(.btn)) {
        color: inherit;
        text-decoration: none;
    }
    .shop-page a.text-link { color: var(--color-primary); }
    .shop-page a.text-link:hover, .card-title a:hover {
        color: var(--color-primary);
        text-decoration: underline;
    }
    .muted { color: var(--color-muted); }
    .page-title {
        font-size: var(--font-size-heading, 1.5rem);
        margin: calc(var(--space) * 1.5) 0 calc(var(--space) * 2.5);
    }

    /* ---- Buttons ------------------------------------------------------ */
    /* One filled primary action per screen; everything else is a quiet
       outline, the convention the todo and calendar apps follow. */
    .shop-page .btn {
        display: inline-flex;
        align-items: center;
        justify-content: center;
        gap: calc(var(--space) * 0.5);
        width: auto;
        margin: 0;
        padding: calc(var(--space) * 0.625) calc(var(--space) * 1.5);
        font-size: var(--shop-sm);
        font-weight: 500;
        line-height: 1.25;
        border-radius: var(--radius);
        border: 1px solid var(--color-border);
        background-color: transparent;
        color: var(--color-fg);
        box-shadow: none;
        cursor: pointer;
        text-decoration: none;
        white-space: nowrap;
    }
    .shop-page .btn:hover {
        background-color: color-mix(in srgb, var(--color-fg) 6%, var(--color-bg));
        color: var(--color-fg);
    }
    .shop-page .btn:focus-visible {
        outline: 2px solid var(--color-primary);
        outline-offset: 1px;
        box-shadow: none;
    }
    .shop-page .btn-primary {
        background-color: var(--color-primary);
        border-color: var(--color-primary);
        color: var(--color-on-primary);
        font-weight: 600;
    }
    /* Mixed toward the foreground rather than a fixed hover token: the dark
       theme pairs a near-black hover fill with black on-primary text. */
    .shop-page .btn-primary:hover {
        background-color: color-mix(in srgb, var(--color-primary) 85%, var(--color-fg));
        border-color: color-mix(in srgb, var(--color-primary) 85%, var(--color-fg));
        color: var(--color-on-primary);
    }
    .shop-page .btn-danger:hover {
        background-color: var(--color-danger);
        border-color: var(--color-danger);
        color: var(--color-btn-fg);
    }
    .shop-page .btn-lg {
        padding: calc(var(--space) * 1.25) calc(var(--space) * 3);
        font-size: var(--font-size-base);
    }
    .shop-page .btn-block { width: 100%; }

    /* ---- Store bar ---------------------------------------------------- */
    .shop-bar {
        display: flex;
        align-items: stretch;
        gap: calc(var(--space) * 1.5);
        margin-bottom: calc(var(--space) * 1.5);
    }
    /* Search is the store's main control, so it takes the free width; the
       field and its button join into one control. */
    .shop-search {
        display: flex;
        flex: 1 1 320px;
        max-width: 40rem;
        margin: 0;
    }
    .shop-page .shop-search input[type="search"] {
        flex: 1 1 auto;
        min-width: 0;
        height: auto;
        margin: 0;
        border-radius: var(--radius) 0 0 var(--radius);
        font-size: var(--font-size-base);
    }
    .shop-page .shop-search .btn {
        border-radius: 0 var(--radius) var(--radius) 0;
        padding-inline: calc(var(--space) * 2.5);
    }
    .shop-bar-links { display: flex; gap: var(--space); margin-left: auto; }
    .cart-count {
        min-width: 1.35rem;
        padding: 0 0.35rem;
        border-radius: 999px;
        background-color: var(--color-primary);
        color: var(--color-on-primary);
        font-size: 0.75rem;
        font-weight: 700;
        line-height: 1.35rem;
        text-align: center;
    }

    /* Departments: a text nav with the current one underlined, rather than
       a row of pills. */
    .shop-departments {
        display: flex;
        flex-wrap: wrap;
        justify-content: flex-start;
        gap: 0 calc(var(--space) * 3);
        margin-bottom: calc(var(--space) * 3);
        border-bottom: 1px solid var(--color-border);
    }
    .shop-departments a {
        padding: var(--space) 0;
        margin-bottom: -1px;
        border-bottom: 2px solid transparent;
        font-size: var(--shop-sm);
        color: var(--color-muted);
    }
    .shop-page .shop-departments a:hover { color: var(--color-fg); }
    .shop-page .shop-departments a[aria-current="page"] {
        color: var(--color-fg);
        font-weight: 600;
        border-bottom-color: var(--color-primary);
    }

    .shop-promo {
        margin-bottom: calc(var(--space) * 1.5);
        padding: calc(var(--space) * 1.25) calc(var(--space) * 2);
        background-color: var(--color-surface);
        border: 1px solid var(--color-border);
        border-radius: var(--radius);
        font-weight: 500;
    }
    .shop-intro {
        max-width: 72ch;
        margin: 0 0 calc(var(--space) * 3);
        color: var(--color-muted);
        white-space: pre-line;
    }
    .breadcrumb {
        margin-bottom: calc(var(--space) * 2);
        font-size: var(--shop-sm);
        color: var(--color-muted);
    }
    .shop-page .breadcrumb a:hover { color: var(--color-fg); text-decoration: underline; }
    .section-head {
        display: flex;
        align-items: baseline;
        justify-content: space-between;
        gap: var(--space);
        margin-bottom: calc(var(--space) * 1.5);
    }
    .section-head h2 { font-size: 1.25rem; margin: 0; }

    /* ---- Prices and ratings ------------------------------------------- */
    /* Small currency sign, large whole units, raised cents. The decimal
       point is in the DOM but has no width, so the text is still "$19.99". */
    .price {
        display: inline-flex;
        align-items: flex-start;
        font-variant-numeric: tabular-nums;
        font-weight: 600;
        line-height: 1;
        color: var(--color-fg);
    }
    .price-symbol, .price-fraction { font-size: 0.55em; margin-top: 0.12em; }
    .price-symbol { margin-right: 0.05em; }
    .price-dot { font-size: 0; }
    .price--md { font-size: 1.375rem; }
    .price--lg { font-size: 2rem; }
    .rating {
        font-size: var(--shop-sm);
        letter-spacing: 0.04em;
        color: var(--color-fg);
        white-space: nowrap;
    }
    .rating-value { color: var(--color-muted); letter-spacing: 0; }
    .option-summary { font-size: var(--shop-sm); color: var(--color-muted); }

    /* ---- Listings ----------------------------------------------------- */
    .card-title {
        margin: 0;
        font-size: var(--font-size-base);
        font-weight: 500;
        line-height: 1.35;
        overflow-wrap: anywhere;
    }
    .card-desc { margin: 0; font-size: var(--shop-sm); color: var(--color-muted); }
    .product-body {
        flex: 1 1 auto;
        min-width: 0;
        display: flex;
        flex-direction: column;
        align-items: flex-start;
        gap: calc(var(--space) * 0.75);
    }

    /* default layout: one bordered list divided by hairlines, the way the
       todo list is, rather than a stack of separate cards. */
    .product-list { border: 1px solid var(--color-border); border-radius: var(--radius); }
    .product-list > .card {
        padding: calc(var(--space) * 2);
        border-bottom: 1px solid var(--color-border);
    }
    .product-list > .card:last-child { border-bottom: 0; }
    .product-row { display: flex; gap: calc(var(--space) * 2.5); align-items: flex-start; }
    .product-row .product-thumb { flex: 0 0 auto; }

    /* grid layout: borderless tiles, image over text, as on a store's
       category page. Two-line titles keep the rows level. */
    .product-grid {
        display: grid;
        grid-template-columns: repeat(auto-fill, minmax(200px, 1fr));
        gap: calc(var(--space) * 4) calc(var(--space) * 2.5);
    }
    .product-grid .card { display: flex; flex-direction: column; gap: var(--space); }
    .product-grid .product-thumb, .product-grid .product-media {
        width: 100%;
        height: auto;
        aspect-ratio: 1;
        margin-bottom: calc(var(--space) * 0.5);
    }
    .product-grid .card-title {
        display: -webkit-box;
        -webkit-line-clamp: 2;
        -webkit-box-orient: vertical;
        overflow: hidden;
    }

    /* compact_table layout */
    .product-table { width: 100%; border-collapse: collapse; font-size: var(--shop-sm); }
    .product-table th, .product-table td {
        padding: calc(var(--space) * 0.875) var(--space);
        text-align: left;
        vertical-align: middle;
        border-bottom: 1px solid var(--color-border);
        background-color: transparent;
    }
    .product-table thead th { color: var(--color-muted); font-weight: 600; }
    .product-table .num { text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }

    .pagination {
        display: flex;
        align-items: center;
        justify-content: center;
        gap: calc(var(--space) * 2);
        margin-top: calc(var(--space) * 3);
        font-size: var(--shop-sm);
    }
    .pagination .is-disabled { opacity: 0.45; pointer-events: none; }
    .empty-state {
        padding: calc(var(--space) * 6) calc(var(--space) * 2);
        text-align: center;
        color: var(--color-muted);
        border: 1px dashed var(--color-border);
        border-radius: var(--radius);
    }
    .empty-state p { margin-bottom: calc(var(--space) * 2); }

    /* ---- Product page ------------------------------------------------- */
    .product-detail {
        display: grid;
        grid-template-columns: minmax(0, 400px) minmax(0, 1fr);
        gap: calc(var(--space) * 5);
        align-items: start;
    }
    .product-gallery {
        display: flex;
        justify-content: center;
        padding: calc(var(--space) * 3);
        background-color: var(--color-surface);
        border-radius: var(--radius);
    }
    .buy-box { display: flex; flex-direction: column; gap: calc(var(--space) * 1.5); }
    /* Retailer titles run to three lines; a medium weight keeps them from
       shouting over the price. */
    .buy-box h1 {
        font-size: calc(var(--font-size-base) * 1.5);
        font-weight: 500;
        line-height: 1.3;
        margin: 0;
    }
    .buy-box form { margin: calc(var(--space) * 1) 0 0; }
    .option-group { margin-bottom: calc(var(--space) * 1.5); }
    .option-group label {
        display: block;
        margin-bottom: calc(var(--space) * 0.5);
        font-size: var(--shop-sm);
        font-weight: 600;
    }
    .option-group select, .option-group input { margin-bottom: 0; }
    .option-values select { width: auto; min-width: 14rem; max-width: 100%; }
    .product-buy { display: flex; align-items: stretch; gap: var(--space); margin-top: calc(var(--space) * 2); }
    .shop-page .product-buy input[type="number"] { width: 5rem; margin: 0; }
    .about-item {
        margin-top: calc(var(--space) * 2);
        padding-top: calc(var(--space) * 2.5);
        border-top: 1px solid var(--color-border);
        max-width: 72ch;
    }
    .about-item h2 { font-size: 1.125rem; margin-bottom: var(--space); }
    .about-item li { margin-bottom: calc(var(--space) * 0.5); }

    /* Hotlinked product imagery (apps.onlineshop.product_images=hotlink).
       A CSS-only carousel: one radio per slide, one label per dot, so the
       controls are real clickable elements without any JavaScript. The glyph
       stays in the markup as the fallback and is revealed by `images-failed`,
       which each <img>'s onerror sets when a fetch fails. */
    .product-media {
        position: relative;
        width: var(--thumb-size, 120px);
        height: var(--thumb-size, 120px);
    }
    .product-media .carousel-state { display: none; }
    .product-media .carousel-slide {
        display: none;
        width: 100%;
        height: 100%;
        object-fit: contain;
        background-color: var(--color-surface);
        border-radius: var(--radius);
    }
    /* Each radio reveals the image immediately following it. */
    .product-media .carousel-state:checked + .carousel-slide { display: block; }
    /* The glyph sits underneath and only shows if every image failed. */
    .product-media > svg { display: none; }
    .product-media.images-failed .carousel-slide { display: none !important; }
    .product-media.images-failed > svg { display: block; width: 100%; height: 100%; }
    .product-media.images-failed .carousel-dots { display: none; }
    .carousel-dots {
        position: absolute;
        bottom: 4px;
        left: 0;
        right: 0;
        display: flex;
        justify-content: center;
        gap: 5px;
    }
    .carousel-dot {
        width: 9px;
        height: 9px;
        border-radius: 50%;
        background-color: var(--color-border);
        border: 1px solid var(--color-muted);
        cursor: pointer;
        margin: 0;
    }
    .carousel-dot:hover { background-color: var(--color-primary); }
    /* Fill the dot matching the selected slide. One rule per position rather
       than `:has()`, and capped at MAX_IMAGES in scripts/fetch_webshop.py. */
    .carousel-state:nth-of-type(1):checked ~ .carousel-dots .carousel-dot:nth-child(1),
    .carousel-state:nth-of-type(2):checked ~ .carousel-dots .carousel-dot:nth-child(2),
    .carousel-state:nth-of-type(3):checked ~ .carousel-dots .carousel-dot:nth-child(3),
    .carousel-state:nth-of-type(4):checked ~ .carousel-dots .carousel-dot:nth-child(4) {
        background-color: var(--color-primary);
        border-color: var(--color-primary);
    }

    /* ---- Cart, checkout and orders ------------------------------------ */
    .cart-layout, .checkout-layout {
        display: grid;
        grid-template-columns: minmax(0, 1fr) 360px;
        gap: calc(var(--space) * 4);
        align-items: start;
    }
    .cart-lines { border: 1px solid var(--color-border); border-radius: var(--radius); }
    .cart-lines > .card {
        padding: calc(var(--space) * 2);
        border-bottom: 1px solid var(--color-border);
    }
    .cart-lines > .card:last-child { border-bottom: 0; }
    .cart-lines > .card.is-deselected .cart-line > :not(.cart-line-body) { opacity: 0.5; }
    .cart-line { display: flex; gap: calc(var(--space) * 2); align-items: flex-start; }
    .cart-line .product-thumb { flex: 0 0 auto; }
    .cart-line-body {
        flex: 1 1 auto;
        min-width: 0;
        display: flex;
        flex-direction: column;
        gap: calc(var(--space) * 0.5);
    }
    .line-total { font-weight: 600; font-variant-numeric: tabular-nums; white-space: nowrap; }
    .line-note { font-size: var(--shop-sm); color: var(--color-muted); }
    /* Row actions sit beneath the item, quiet, like todo's Edit/Remove. */
    .cart-actions {
        display: flex;
        flex-wrap: wrap;
        align-items: stretch;
        gap: var(--space);
        margin-top: calc(var(--space) * 0.75);
    }
    .cart-actions form { display: flex; align-items: stretch; gap: calc(var(--space) * 0.5); margin: 0; }
    .shop-page .cart-actions input[type="number"] {
        width: 4.5rem;
        height: auto;
        margin: 0;
        padding-block: calc(var(--space) * 0.5);
        font-size: var(--shop-sm);
    }
    .option-chips { display: flex; flex-wrap: wrap; gap: calc(var(--space) * 0.5); }
    .option-chip {
        padding: 0.05rem 0.5rem;
        background-color: var(--color-surface);
        border: 1px solid var(--color-border);
        border-radius: var(--radius);
        font-size: var(--shop-sm);
        color: var(--color-fg);
    }

    /* The order summary: the one place totals and the next step live. */
    .summary {
        position: sticky;
        top: calc(var(--space) * 2);
        padding: calc(var(--space) * 2.5);
        background-color: var(--color-surface);
        border: 1px solid var(--color-border);
        border-radius: var(--radius);
    }
    .summary h2 { font-size: 1.125rem; margin: 0 0 calc(var(--space) * 1.5); }
    .summary-row {
        display: flex;
        justify-content: space-between;
        gap: var(--space);
        margin-bottom: var(--space);
        font-size: var(--shop-sm);
        font-variant-numeric: tabular-nums;
    }
    .summary-total {
        margin: calc(var(--space) * 1.5) 0 calc(var(--space) * 2);
        padding-top: calc(var(--space) * 1.5);
        border-top: 1px solid var(--color-border);
        font-size: 1.125rem;
        font-weight: 700;
    }
    .summary .cart-total { font-size: inherit; }
    .checkout-line {
        display: flex;
        gap: calc(var(--space) * 1.5);
        align-items: flex-start;
        padding: var(--space) 0;
        border-bottom: 1px solid var(--color-border);
        font-size: var(--shop-sm);
    }
    .checkout-line .card-title { font-size: var(--shop-sm); }
    .checkout-line > .product-thumb, .checkout-line > .product-media { flex: 0 0 auto; }
    /* The summary column is narrow; full retailer titles would run to six
       lines. The order history below has the room and keeps them whole. */
    .summary .checkout-line .card-title {
        display: -webkit-box;
        -webkit-line-clamp: 2;
        -webkit-box-orient: vertical;
        overflow: hidden;
    }
    .checkout-form {
        padding: calc(var(--space) * 3);
        border: 1px solid var(--color-border);
        border-radius: var(--radius);
    }
    .checkout-form h2 { font-size: 1.125rem; margin-bottom: calc(var(--space) * 2); }
    .form-error {
        margin-bottom: calc(var(--space) * 2);
        padding: calc(var(--space) * 1.25) calc(var(--space) * 2);
        border: 1px solid var(--color-danger);
        border-radius: var(--radius);
        background-color: color-mix(in srgb, var(--color-danger) 8%, var(--color-bg));
        color: var(--color-fg);
    }

    .order-card {
        margin-bottom: calc(var(--space) * 2.5);
        border: 1px solid var(--color-border);
        border-radius: var(--radius);
        overflow: hidden;
    }
    /* The order header: when, how much, to whom, and which order. */
    .order-head {
        display: flex;
        flex-wrap: wrap;
        gap: calc(var(--space) * 1.5) calc(var(--space) * 4);
        padding: calc(var(--space) * 1.5) calc(var(--space) * 2);
        background-color: var(--color-surface);
        border-bottom: 1px solid var(--color-border);
        font-size: var(--shop-sm);
    }
    .order-head > div { display: flex; flex-direction: column; gap: 0.15rem; }
    .order-head .order-id { margin-left: auto; text-align: right; }
    .order-label { color: var(--color-muted); }
    .order-lines { padding: calc(var(--space) * 0.5) calc(var(--space) * 2); }
    .order-lines .checkout-line:last-child { border-bottom: 0; }
    .status-pill {
        align-self: flex-start;
        padding: 0.05rem 0.55rem;
        border-radius: 999px;
        background-color: color-mix(in srgb, var(--color-primary) 14%, var(--color-bg));
        color: var(--color-fg);
        font-size: 0.8125rem;
        font-weight: 600;
    }
    .order-id .status-pill { align-self: flex-end; }
    .order-id .order-receipt { align-self: flex-end; font-weight: 600; }

    /* default layout keeps "Return to List of Apps" a full-size outlined
       button, as the other apps do: the cross-app navigation tasks need a
       screenshot agent to find it at a glance. */
    .shop-footer { margin-top: calc(var(--space) * 5); }
    .shop-page a.shop-return[role="button"] {
        width: auto;
        padding: calc(var(--space) * 1.25) calc(var(--space) * 3);
        font-size: var(--font-size-base);
        font-weight: 400;
        background-color: var(--color-bg);
        border: 1px solid var(--color-border);
        color: var(--color-primary);
        box-shadow: none;
    }
    .shop-page a.shop-return[role="button"]:hover {
        background-color: color-mix(in srgb, var(--color-primary) 8%, var(--color-bg));
        color: var(--color-primary);
    }

    @media (max-width: 48rem) {
        .shop-page { padding: calc(var(--space) * 2); }
        .shop-bar { flex-wrap: wrap; }
        .shop-search { order: 3; flex-basis: 100%; max-width: none; }
        .product-detail, .cart-layout, .checkout-layout { grid-template-columns: 1fr; }
        .summary { position: static; }
        .product-row .product-thumb, .product-row .product-media { width: 88px; height: 88px; }
    }
""")


# --------------------------------------------------------------------------
# Config helpers
# --------------------------------------------------------------------------

def _cfg():
    return app.config.onlineshop


def current_layout():
    """Selected layout, or ``default`` before ``set_environment`` has run."""
    config = getattr(app, "config", None)
    if config is None:
        return "default"
    return getattr(config.onlineshop, "layout", "default")


def shop_theme():
    """The active theme's ``:root`` token block, resolved per-request so live
    ``reconfigure`` theme swaps take effect."""
    return theme_style(app.config, "onlineshop")


def language() -> str:
    """The shop's UI language, from its content pack's ``content_language``.

    English before ``set_environment`` has run, so a component rendered in
    isolation still has text.
    """
    config = getattr(app, "config", None)
    return i18n.language_of(config.onlineshop) if config is not None else i18n.ENGLISH


def L(key: str, default: str, **fmt) -> str:
    """One of the shop's own UI strings, from its content pack.

    The English text lives twice on purpose: in ``content/default.yaml``
    (which every pack composes on top of, so it is always present) and here
    as the fallback, so a hand-built config without the key -- or a component
    rendered before ``set_environment`` -- still reads the reference English.
    ``fmt`` fills ``{name}`` placeholders after lookup, so a translation can
    move them.
    """
    config = getattr(app, "config", None)
    text = i18n.label(config.onlineshop if config is not None else None, key, default)
    return text.format(**fmt) if fmt else text


def L_count(key: str, count: int, one: str, many: str) -> str:
    """A counted phrase: ``<key>_one_label`` for exactly one, ``<key>_label``
    otherwise. German and English need both forms; Mandarin sets them equal."""
    if count == 1:
        return L(f"{key}_one_label", one, count=count)
    return L(f"{key}_label", many, count=count)


def _set_html_lang(req):
    """``<html lang>`` from the content pack, so the browser picks CJK glyph
    variants under ``mandarin`` and the accessibility tree names the language.

    Beforeware rather than a per-handler argument: FastHTML deep-copies the
    app's ``htmlkw`` onto every request before this runs, so setting it here
    reaches every page, and the start page merging these routes into its own
    table does not change which app's beforeware they run.
    """
    req.htmlkw["lang"] = i18n.html_lang(language())


app.before.append(Beforeware(_set_html_lang))


def _thumb_tone() -> str:
    """``light`` | ``dark`` | ``mono``: the active theme's tone, which picks
    the placeholder thumbnails' palette (see ``_glyph_svg``)."""
    config = getattr(app, "config", None)
    if config is None:
        return "light"
    tone = str(theme_asset(config, "onlineshop", "tone", "light"))
    return tone if tone in ("dark", "mono") else "light"


def _currency():
    return getattr(_cfg(), "currency_symbol", "$")


def money(amount: float) -> str:
    return f"{_currency()}{amount:,.2f}"


def _per_page() -> int:
    return int(getattr(_cfg(), "products_per_page", 10))


def image_mode() -> str:
    """``glyphs`` (default) or ``hotlink``.

    Read per-request rather than cached so a live ``reconfigure`` can flip it,
    and tolerant of being called before ``set_environment`` has run.
    """
    config = getattr(app, "config", None)
    if config is None:
        return "glyphs"
    mode = str(getattr(config.onlineshop, "product_images", "glyphs")).lower()
    return mode if mode in ("glyphs", "hotlink") else "glyphs"


def _categories() -> dict:
    """Category slug -> display label, as an ordinary dict."""
    raw = getattr(_cfg(), "categories", {}) or {}
    return {str(k): str(v) for k, v in raw.items()}


def _plain(value):
    """OmegaConf containers -> plain Python, leaving primitives untouched."""
    from omegaconf import DictConfig, ListConfig, OmegaConf

    if isinstance(value, (DictConfig, ListConfig)):
        return OmegaConf.to_container(value, resolve=True)
    return value


# --------------------------------------------------------------------------
# Seeding
# --------------------------------------------------------------------------

def _row(table, pk):
    """Look up a row by primary key, or ``None`` if it does not exist.

    ``fastlite``'s ``Table.get`` raises ``NotFoundError`` unless it is given an
    explicit default, so every miss -- an unknown sku in a URL, a cart line
    deleted in another tab -- would otherwise surface as a 500.
    """
    return table.get(pk, default=None)


def _options_key(options: dict) -> str:
    """Canonical JSON for a chosen-options mapping.

    Sorted keys so that ``{"size": "m", "color": "navy"}`` and
    ``{"color": "navy", "size": "m"}`` collapse to the same cart line.
    """
    return json.dumps({str(k): str(v) for k, v in sorted((options or {}).items())})


def _build_fts():
    """(Re)build the FTS5 index over the catalog.

    Standalone rather than an external-content table: the catalog is a few
    dozen rows re-seeded on every launch, so the duplicated text costs
    nothing and avoids having to keep triggers in sync.
    """
    db.execute("DROP TABLE IF EXISTS products_fts")
    db.execute(
        "CREATE VIRTUAL TABLE products_fts USING fts5("
        "sku UNINDEXED, title, bullets, description, options, "
        # Fold diacritics on the index side so "creme" finds "Crème";
        # `_fts_match_query` folds the query side to match. `2` rather than
        # the default `1` also folds letters carrying several marks.
        "tokenize = 'unicode61 remove_diacritics 2')"
    )
    for product in products():
        # Option values are indexed as well, matching the document the
        # original indexed (title + description + first bullet + option text),
        # so a search for "walnut" or "espresso" finds products offering it.
        option_text = " ".join(
            f"{name} {' '.join(values)}"
            for name, values in json.loads(product.options).items()
        )
        db.execute(
            "INSERT INTO products_fts (sku, title, bullets, description, options) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                product.sku,
                product.title,
                " ".join(json.loads(product.bullets)),
                product.description,
                option_text,
            ),
        )


def _seed_products(config):
    for raw in shop_products(config.onlineshop):
        products.insert(
            Product(
                sku=str(raw["sku"]),
                title=str(raw.get("title", "")),
                price=float(raw.get("price", 0.0)),
                category=str(raw.get("category", "")),
                rating=float(raw.get("rating", 0.0)),
                description=str(raw.get("description", "")).strip(),
                breadcrumb=json.dumps([str(c) for c in raw.get("breadcrumb", [])]),
                bullets=json.dumps([str(b) for b in raw.get("bullets", [])]),
                options=json.dumps(
                    {
                        str(name): [str(v) for v in values]
                        for name, values in (raw.get("options", {}) or {}).items()
                    }
                ),
                images=json.dumps([str(u) for u in (raw.get("images", []) or [])]),
            )
        )


def _validated_options(sku: str, chosen: dict) -> dict:
    """Drop configured options the product does not actually offer.

    A typo in the seed config should not take the whole launch down, but it
    also should not silently create a cart line the UI can never reproduce, so
    the bad option is dropped with a warning.
    """
    product = _row(products, sku)
    available = json.loads(product.options)
    kept = {}
    for name, value in (chosen or {}).items():
        name, value = str(name), str(value)
        if name in available and value in available[name]:
            kept[name] = value
        else:
            print(f"Warning: onlineshop seed: {sku} has no option {name}={value!r}, dropping")
    return kept


def _seed_cart(config):
    for raw in _plain(getattr(config.onlineshop, "cart", [])) or []:
        sku = str(raw["sku"])
        if _row(products, sku) is None:
            print(f"Warning: onlineshop seed: cart references unknown sku {sku!r}, skipping")
            continue
        cart_items.insert(
            CartItem(
                id=None,
                sku=sku,
                options=_options_key(_validated_options(sku, raw.get("options", {}))),
                quantity=int(raw.get("quantity", 1)),
                selected=bool(raw.get("selected", True)),
            )
        )


def _seed_orders(config):
    for raw in _plain(getattr(config.onlineshop, "orders", [])) or []:
        lines = []
        total = 0.0
        for line in raw.get("items", []) or []:
            sku = str(line["sku"])
            product = _row(products, sku)
            if product is None:
                print(f"Warning: onlineshop seed: order references unknown sku {sku!r}, skipping")
                continue
            quantity = int(line.get("quantity", 1))
            lines.append((sku, _options_key(_validated_options(sku, line.get("options", {}))),
                          quantity, product.price))
            total += product.price * quantity

        order_id = str(raw.get("order_id") or uuid.uuid4().hex[:8])
        orders.insert(
            Order(
                order_id=order_id,
                name=str(raw.get("name", "")),
                address=str(raw.get("address", "")),
                date=str(raw.get("date", "")),
                status=str(raw.get("status", NEW_ORDER_STATUS)),
                # Prefer the configured total when given, so a fixture can pin
                # a historical price that no longer matches the catalog.
                total=float(raw["total"]) if raw.get("total") is not None else round(total, 2),
                card_last4=str(raw.get("card_last4", "")),
            )
        )
        for sku, options, quantity, unit_price in lines:
            order_items.insert(
                OrderItem(
                    id=None,
                    order_id=order_id,
                    sku=sku,
                    options=options,
                    quantity=quantity,
                    unit_price=unit_price,
                )
            )


# --------------------------------------------------------------------------
# Receipts
# --------------------------------------------------------------------------

RECEIPTS_FOLDER = "Receipts"
SHOP_NAME = "OpenShop"


def receipt_name(order_id: str) -> str:
    """``OpenShop order <order_id>.pdf`` -- the id exactly as the order stores
    it, so a scorer can swap it for its token by plain substitution."""
    return f"{SHOP_NAME} order {order_id}.pdf"


def receipt_path(order_id: str) -> str:
    return f"{RECEIPTS_FOLDER}/{receipt_name(order_id)}"


def _option_text(options_key: str) -> str:
    chosen = json.loads(options_key or "{}")
    return ", ".join(f"{k}: {v}" for k, v in sorted(chosen.items()))


def receipt_pdf(order) -> bytes:
    """The order's receipt, rendered from the order and its lines only."""
    lines = []
    for row in _lines_for(order.order_id):
        product = _row(products, row.sku)
        title = product.title if product else row.sku
        options = _option_text(row.options)
        lines.append([
            f"{title} ({options})" if options else title,
            str(row.quantity),
            money(row.unit_price),
            money(row.unit_price * row.quantity),
        ])
    return receipts.render(
        {
            "shop": SHOP_NAME,
            "order_id": order.order_id,
            "placed": order.date,
            "status": order.status,
            "name": order.name,
            "address": order.address,
            "card_last4": order.card_last4,
            "lines": lines,
            "total": money(order.total),
        }
    )


def _point_store_at_files() -> None:
    """Point the shared store at this run's Files root.

    The Files app configures it at launch, and this is a no-op then. Doing it
    here too keeps a shop stood up on its own (its tests, a standalone run)
    writing into its own run's store rather than whichever one was configured
    last in the process. A config without Files is refused: every checkout
    writes a receipt (see ``availability.require_files``).
    """
    config = app.config
    require_files(config)
    code = getattr(getattr(config, "code_editor", None), "database_path", None)
    files_store.configure(config.files.root, code, config.files.today)


def write_receipt(order, *, dated_by_order: bool = False) -> str:
    """Save the order's receipt into Files; returns its path.

    A seeded order's receipt is dated by the order (``dated_by_order``); one
    written at checkout gets the store's pinned today, like any new file --
    the order row itself carries the wall-clock checkout time.

    Idempotent: a receipt already there with these bytes is left alone, so
    re-seeding the shop over a store the Files app didn't reset doesn't grow
    " (2)" copies.
    """
    _point_store_at_files()
    data = receipt_pdf(order)
    path = receipt_path(order.order_id)
    if files_store.exists(path) and files_store.read(path) == data:
        return path
    return files_store.save(
        RECEIPTS_FOLDER, receipt_name(order.order_id), data,
        modified=order.date if dated_by_order else None,
    )


def seed_receipts():
    """A receipt for every order in the shop. Public because a Files-only
    re-seed empties the store: a full reset re-runs the shop after Files,
    and anything resetting Files alone calls this to put receipts back."""
    for order in orders():
        write_receipt(order, dated_by_order=True)


def set_environment(config):
    """Create the tables and re-seed them from the Hydra config."""
    with _db_lock:
        _set_environment(config)


def _set_environment(config):
    global app, logo_title_container
    global db, products, cart_items, orders, order_items

    app.config = config
    db = database(config.onlineshop.database_path)

    # Table names are given explicitly. Left to itself fastlite derives them
    # from the class name and singularises, which produces a table called
    # `order` -- a SQL reserved word that has to be quoted in every hand-written
    # query. The point of this schema is that other apps and humans can read it
    # directly, so the names are plural and boring.
    products = db.create(Product, name="products", pk="sku")
    cart_items = db.create(CartItem, name="cart_items", pk="id")
    orders = db.create(Order, name="orders", pk="order_id")
    order_items = db.create(OrderItem, name="order_items", pk="id")

    # set_environment is called again on reset, so clear before re-seeding
    # rather than relying on the caller having dropped the tables.
    for table in (order_items, orders, cart_items, products):
        table.delete_where()

    _seed_products(config)
    _build_fts()
    _seed_cart(config)
    _seed_orders(config)
    seed_receipts()

    logo_title_container = create_logo_header(
        app_config=config.start_page.apps.onlineshop,
        apps_config=config,
        base_url="/onlineshop",
        current_file_path=__file__,
    )


# --------------------------------------------------------------------------
# Search
# --------------------------------------------------------------------------

def _fold(text: str) -> str:
    """Lowercase and strip diacritics: ``"Crème"`` -> ``"creme"``."""
    decomposed = unicodedata.normalize("NFKD", (text or "").lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


def _fts_match_query(text: str) -> str | None:
    """Turn free text into an FTS5 MATCH expression.

    Tokens are quoted and OR-ed: quoting keeps FTS5 operators in user input
    (``*``, ``NEAR``, an unbalanced quote) from being interpreted or raising,
    and OR rather than AND matches how the original behaved -- a query returns
    its best partial matches instead of nothing.

    The text is accent-folded first, and tokens are runs of any Unicode
    letter or digit. An ASCII-only ``[0-9a-z]+`` split "crème" into "cr" and
    "me", so accented queries never matched.
    """
    tokens = re.findall(r"[^\W_]+", _fold(text))
    if not tokens:
        return None
    return " OR ".join(f'"{token}"' for token in tokens)


def search_products(keywords: str) -> list:
    """Products matching ``keywords``, best first, ranked by FTS5 BM25.

    Column weights favour a title hit over an option or bullet hit over a
    description hit. ``bm25()`` returns a negative score where more negative
    is a better match, so ascending order is best-first.
    """
    match = _fts_match_query(keywords)
    if match is None:
        return list(products())
    rows = db.q(
        "SELECT sku FROM products_fts WHERE products_fts MATCH ? "
        "ORDER BY bm25(products_fts, 0.0, 10.0, 3.0, 1.0, 3.0)",
        (match,),
    )
    return [_row(products, row["sku"]) for row in rows]


def paginate(items: list, page: int) -> list:
    per_page = _per_page()
    return items[(page - 1) * per_page: page * per_page]


# --------------------------------------------------------------------------
# Components
# --------------------------------------------------------------------------

# Product imagery is generated rather than fetched. The original pointed every
# thumbnail at an Amazon CDN URL, which is outbound network the eval nodes do
# not have (and which `tests/test_no_egress.py` exists to prevent). A
# deterministic swatch keyed on the sku gives each product a stable, visually
# distinct image with no files and no requests.
_SWATCH_HUES = (12, 38, 64, 96, 140, 175, 205, 232, 262, 291, 318, 344)

# Line-art glyphs, each drawn inside a 100x100 box. An entry is either a path
# `d` string or a ("c", cx, cy, r) circle. Stroke-only, so a glyph inherits the
# swatch's foreground colour and stays legible at 72px in the cart.
_GLYPHS: dict[str, list] = {
    # electronics
    "headphones": ["M22 64 V50 a28 28 0 0 1 56 0 V64",
                   "M15 62 h15 v25 h-15 z", "M70 62 h15 v25 h-15 z"],
    "monitor": ["M14 24 h72 v44 h-72 z", "M50 68 v10", "M34 82 h32"],
    "keyboard": ["M12 36 h76 v34 h-76 z",
                 "M22 46 h8 M38 46 h8 M54 46 h8 M70 46 h8", "M32 60 h36"],
    "speaker": ["M28 14 h44 v72 h-44 z", ("c", 50, 36, 11), ("c", 50, 65, 7)],
    "hub": ["M18 46 h64 v20 h-64 z", "M32 46 v-16 M50 46 v-22 M68 46 v-16"],
    # home & kitchen
    "pan": ["M18 44 h50 v28 a12 12 0 0 1 -12 12 h-26 a12 12 0 0 1 -12 -12 z",
            "M68 52 h18", "M14 44 h58"],
    "mug": ["M24 38 h40 v34 a10 10 0 0 1 -10 10 h-20 a10 10 0 0 1 -10 -10 z",
            "M64 46 h8 a11 11 0 0 1 0 22 h-8",
            "M36 28 q5 -8 0 -15 M52 28 q5 -8 0 -15"],
    "kettle": ["M30 46 h34 v28 a10 10 0 0 1 -10 10 h-14 a10 10 0 0 1 -10 -10 z",
               "M64 52 q17 -5 14 -24", "M36 46 q13 -18 26 0"],
    "board": ["M26 18 h40 a8 8 0 0 1 8 8 v48 a8 8 0 0 1 -8 8 h-40 a8 8 0 0 1 -8 -8 "
              "v-48 a8 8 0 0 1 8 -8 z", ("c", 46, 30, 4)],
    # furniture
    "table": ["M12 40 h76", "M24 40 v36 M76 40 v36"],
    "chair": ["M32 16 v42 M68 16 v42", "M24 58 h52", "M32 58 v26 M68 58 v26",
              "M32 30 h36"],
    "shelf": ["M22 14 h56 v72 h-56 z", "M22 38 h56 M22 62 h56"],
    "desk": ["M14 38 h72", "M50 38 v36", "M32 80 h36"],
    # apparel
    "shirt": ["M36 18 l-20 12 l10 14 l10 -6 v44 h28 v-44 l10 6 l10 -14 l-20 -12 z",
              "M42 18 q8 10 16 0"],
    "jacket": ["M36 18 l-20 12 l10 14 l10 -6 v44 h28 v-44 l10 6 l10 -14 l-20 -12 z",
               "M50 32 v50"],
    "shoe": ["M14 68 h58 a12 12 0 0 0 12 -11 l-24 -22 l-10 8 l-14 -6 l-22 10 z",
             "M40 46 l9 7 M50 41 l9 7"],
    "scarf": ["M30 20 q20 14 40 0", "M34 36 q16 12 32 0", "M40 50 v32 M60 50 v32"],
    # outdoors
    "tent": ["M12 78 L50 20 L88 78 z", "M50 78 L38 46 M50 78 L62 46"],
    "sleepingbag": ["M32 18 h36 a10 10 0 0 1 10 10 v42 a16 16 0 0 1 -16 16 h-24 "
                    "a16 16 0 0 1 -16 -16 v-42 a10 10 0 0 1 10 -10 z", "M60 22 v60"],
    "poles": ["M34 16 v68 M66 16 v68", "M28 16 h12 M60 16 h12"],
    "bottle": ["M42 14 h16 v14 l7 12 v48 a7 7 0 0 1 -7 7 h-16 a7 7 0 0 1 -7 -7 "
               "v-48 l7 -12 z", "M35 56 h30"],
    "backpack": ["M26 34 h48 v46 a7 7 0 0 1 -7 7 h-34 a7 7 0 0 1 -7 -7 z",
                 "M38 34 q12 -20 24 0", "M36 60 h28 v20 h-28 z"],
    # beauty
    "dropper": ["M38 40 h24 v34 a9 9 0 0 1 -9 9 h-6 a9 9 0 0 1 -9 -9 z",
                "M44 40 v-18 h12 v18", "M44 16 h12"],
    "jar": ["M30 46 h40 v28 a9 9 0 0 1 -9 9 h-22 a9 9 0 0 1 -9 -9 z",
            "M26 32 h48 v14 h-48 z"],
    "tube": ["M38 34 h24 v42 a9 9 0 0 1 -9 9 h-6 a9 9 0 0 1 -9 -9 z",
             "M42 20 h16 v14 h-16 z", "M38 34 h24"],
    # grocery
    "beans": [("c", 40, 42, 13), "M40 29 q7 13 0 26", ("c", 62, 64, 13),
              "M62 51 q7 13 0 26"],
    "tin": ["M32 32 h36 v52 h-36 z", "M28 20 h44 v12 h-44 z", "M32 56 h36"],
    "oil": ["M44 14 h12 v18 l8 12 v42 h-28 v-42 l8 -12 z", "M36 60 h28"],
    "honey": ["M32 40 h36 v34 a9 9 0 0 1 -9 9 h-18 a9 9 0 0 1 -9 -9 z",
              "M32 40 q18 -14 36 0", "M40 56 h20"],
    "chocolate": ["M22 28 h56 v46 h-56 z", "M22 51 h56 M41 28 v46 M59 28 v46"],
    # office
    "notebook": ["M28 16 h44 v70 h-44 z", "M37 16 v70",
                 "M45 34 h20 M45 48 h20 M45 62 h20"],
    "pen": ["M60 16 l24 24 l-44 44 l-24 -24 z", "M16 60 l-4 30 l30 -4",
            "M52 24 l24 24"],
    "organizer": ["M18 40 h64 v40 h-64 z", "M40 40 v40 M60 40 v40",
                  "M26 40 v-14 M32 40 v-18"],
    "lamp": ["M32 20 h36 l10 22 h-56 z", "M50 42 v34", "M32 82 h36"],
    "shredder": ["M18 30 h64 v24 h-64 z", ("c", 70, 42, 4),
                 "M30 62 v22 M42 62 v16 M54 62 v22 M66 62 v16"],
}

# Title keyword -> glyph. First match wins, so order matters where a title
# could hit two entries ("standing desk" must beat nothing, "dining table"
# must not be caught by a later, broader word).
#
# Keywords match on word boundaries, not as bare substrings -- see
# `_GLYPH_PATTERNS`. Real catalog titles are long retailer strings, and
# "pen" inside "Open Toe Sandal" or "tent" inside "content" put obviously
# wrong line art on the listing before the boundaries went in.
_GLYPH_KEYWORDS: tuple[tuple[str, str], ...] = (
    ("headphone", "headphones"), ("earbud", "headphones"), ("headset", "headphones"),
    ("monitor", "monitor"), ("keyboard", "keyboard"), ("speaker", "speaker"),
    # The hub glyph is a box with leads coming out of it, which reads well for
    # anything that plugs into something else.
    ("hub", "hub"), ("cable", "hub"), ("cord", "hub"), ("charger", "hub"),
    ("adapter", "hub"), ("usb", "hub"), ("hard drive", "hub"),
    ("cookware", "pan"), ("skillet", "pan"), ("frying pan", "pan"),
    ("pour-over", "mug"), ("coffee set", "mug"), ("mug", "mug"),
    ("kettle", "kettle"), ("cutting board", "board"), ("mirror", "board"),
    # Furniture. "table" is broad but unambiguous within a product title.
    ("dining table", "table"), ("console table", "table"), ("coffee table", "table"),
    ("sofa table", "table"), ("vanity", "table"), ("table", "table"),
    ("office chair", "chair"), ("armchair", "chair"), ("chair", "chair"),
    ("stool", "chair"), ("sofa", "chair"), ("couch", "chair"),
    # "desk" is deliberately late: "Desk Organizer" and "LED Desk Lamp" both
    # contain it and must not be caught by the standing-desk entry.
    ("bookcase", "shelf"), ("shelf", "shelf"), ("shelving", "shelf"),
    ("desk organizer", "organizer"), ("lamp", "lamp"), ("desk", "desk"),
    ("sweater", "shirt"), ("shirt", "shirt"), ("blouse", "shirt"),
    ("dress", "shirt"), ("lingerie", "shirt"), ("sleepwear", "shirt"),
    ("pajama", "shirt"), ("bra", "shirt"), ("shorts", "shirt"),
    ("jacket", "jacket"), ("coat", "jacket"), ("hoodie", "jacket"),
    ("shoes", "shoe"), ("sandal", "shoe"), ("sneaker", "shoe"), ("boot", "shoe"),
    ("scarf", "scarf"),
    ("tent", "tent"), ("sleeping bag", "sleepingbag"), ("poles", "poles"),
    ("water bottle", "bottle"), ("tumbler", "bottle"),
    ("daypack", "backpack"), ("backpack", "backpack"),
    # Beauty. dropper = serum bottle, tube = squeezable, jar = potted.
    ("serum", "dropper"), ("hair treatment", "dropper"), ("essence", "dropper"),
    ("cleanser", "tube"), ("sunscreen", "tube"), ("shampoo", "tube"),
    ("conditioner", "tube"), ("lotion", "tube"), ("lipstick", "tube"),
    ("mascara", "tube"), ("toothpaste", "tube"), ("trimmer", "tube"),
    ("razor", "tube"), ("hair", "tube"),
    ("mask", "jar"), ("makeup", "jar"), ("blush", "jar"), ("cream", "jar"),
    ("balm", "jar"), ("powder", "jar"),
    ("mouthwash", "bottle"), ("perfume", "bottle"), ("fragrance", "bottle"),
    ("coffee beans", "beans"), ("coffee", "beans"), ("matcha", "tin"),
    ("tea", "tin"), ("olive oil", "oil"), ("oil", "oil"),
    ("honey", "honey"), ("chocolate", "chocolate"), ("candy", "chocolate"),
    ("notebook", "notebook"), ("journal", "notebook"), ("planner", "notebook"),
    ("pen", "pen"), ("pencil", "pen"), ("marker", "pen"),
    ("shredder", "shredder"),
)

# Keywords compiled with word boundaries, in table order. `\b` on both ends
# means "pen" matches "Fountain Pen" and "Pen, Black" but not "Open" or
# "Pendant"; multi-word keywords are unaffected. The optional `(?:e?s)?`
# keeps plurals working, which the bare substring match used to get for free
# -- without it "headphone" stops matching "Headphones". Built once at import.
_GLYPH_PATTERNS: tuple[tuple[re.Pattern, str], ...] = tuple(
    (re.compile(rf"\b{re.escape(keyword)}(?:e?s)?\b"), glyph)
    for keyword, glyph in _GLYPH_KEYWORDS
)

# Fallback when no keyword matches, so a product added to the config without a
# matching keyword still gets something category-appropriate rather than a blank.
_CATEGORY_GLYPHS: dict[str, str] = {
    "electronics": "monitor",
    "home_kitchen": "mug",
    "furniture": "chair",
    "apparel": "shirt",
    "outdoors": "backpack",
    "beauty": "jar",
    "grocery": "tin",
    "office": "notebook",
}


def _glyph_for(product) -> list:
    title = product.title.lower()
    for pattern, glyph in _GLYPH_PATTERNS:
        if pattern.search(title):
            return _GLYPHS[glyph]
    return _GLYPHS[_CATEGORY_GLYPHS.get(product.category, "notebook")]


def _swatch_colors(hue: int) -> tuple[str, str]:
    """(tile fill, line colour) for a thumbnail, by the theme's ``tone``.

    The swatch is painted in the SVG itself, not through a CSS token, so it
    has to ask the theme which way to go: a pale pastel tile on a dark page
    is the brightest thing on screen and reads as a hole in the theme.

    * ``light`` -- pale tile, dark line (the reference rendering)
    * ``dark``  -- deep tile, light line, same hue
    * ``mono``  -- white tile, black line, no hue at all, matching a theme
      whose point is that colour carries no information
    """
    tone = _thumb_tone()
    if tone == "dark":
        return f"hsl({hue}, 28%, 22%)", f"hsl({hue}, 60%, 78%)"
    if tone == "mono":
        return "#ffffff", "#000000"
    return f"hsl({hue}, 42%, 88%)", f"hsl({hue}, 55%, 28%)"


def _glyph_svg(product, size: int = 120):
    """A deterministic line-art thumbnail for a product.

    Generated rather than fetched, and the default for that reason: the eval
    nodes have no outbound network, so a hotlinked image does not arrive there
    while the page still returns 200 -- the failure `tests/test_no_egress.py`
    exists to catch. Drawing the product category makes a listing scan like a
    shop rather than a spreadsheet while staying deterministic,
    dependency-free and about 2kB.

    Hue is keyed on the sku so a product's colour is stable across pages and
    two products in the same category still look distinct.
    """
    hue = _SWATCH_HUES[sum(product.sku.encode()) % len(_SWATCH_HUES)]
    fill, stroke = _swatch_colors(hue)
    marks = []
    for item in _glyph_for(product):
        if isinstance(item, tuple):
            _, cx, cy, r = item
            marks.append(Circle(cx=cx, cy=cy, r=r, fill="none", stroke=stroke,
                                stroke_width=5))
        else:
            marks.append(Path(d=item, fill="none", stroke=stroke, stroke_width=5,
                              stroke_linecap="round", stroke_linejoin="round"))
    return Svg(
        Rect(x=0, y=0, width=100, height=100, rx=10, fill=fill,
             # mono's tile is the page colour, so it needs an edge to exist.
             stroke=stroke if _thumb_tone() == "mono" else None,
             stroke_width=2 if _thumb_tone() == "mono" else None),
        G(*marks),
        width=size, height=size,
        viewBox="0 0 100 100",
        role="img",
        aria_label=product.title,
        cls="product-thumb",
    )


def _product_images(product) -> list[str]:
    """The product's hotlinkable image URLs, empty unless the mode allows them.

    Gated here rather than at each call site so that turning the mode off is
    guaranteed to remove every `<img>` on every page, which is what the egress
    tests assert.
    """
    if image_mode() != "hotlink":
        return []
    try:
        return [u for u in json.loads(product.images or "[]") if u]
    except (TypeError, ValueError, AttributeError):
        return []


def product_image(product, size: int = 120):
    """A product thumbnail: hotlinked photos if configured, else line art.

    `apps.onlineshop.product_images` picks between them and defaults to
    `glyphs`. Under `hotlink` the catalog's own image URLs are rendered, as a
    carousel when a product has more than one, with the glyph kept in the
    markup underneath as a fallback -- see `_image_carousel`.
    """
    urls = _product_images(product)
    if not urls:
        return _glyph_svg(product, size)
    return _image_carousel(product, urls, size)


def _image_carousel(product, urls: list[str], size: int):
    """Hotlinked product photos, with the generated glyph as the fallback.

    Two failure modes have to degrade to the glyph rather than to a broken
    image icon, because a screenshot-scored agent is graded on what the page
    looks like:

    * the host has no outbound network, or the CDN refuses the request. Each
      `<img>` carries an `onerror` that marks the container, and the CSS then
      hides the images and reveals the glyph. Inline rather than a script tag
      so it survives the page being rendered in isolation. One failure takes
      the whole carousel down to the glyph deliberately: the common case is
      "no network", where all of them fail anyway, and a half-populated
      carousel is a worse observation than a consistent one.
    * the product has no usable URLs at all, which `product_image` handles
      before getting here.

    Multiple images become a CSS-only carousel: one radio per slide and a
    label per dot, so the controls are real clickable elements for an agent
    without a line of JavaScript. Single-image products skip the controls.
    """
    # A radio group per product, so two carousels on one listing page do not
    # steer each other.
    group = f"carousel-{product.sku}"
    slides, dots = [], []
    for index, url in enumerate(urls):
        slide_id = f"{group}-{index}"
        slides.append(
            Input(type="radio", name=group, id=slide_id, cls="carousel-state",
                  checked=(index == 0))
        )
        slides.append(
            Img(
                src=url,
                alt=L("image_alt_label", "{title} (image {n} of {total})",
                      title=product.title, n=index + 1, total=len(urls)),
                width=size, height=size,
                loading="lazy",
                cls="carousel-slide",
                onerror="this.closest('.product-media').classList.add('images-failed')",
            )
        )
        dots.append(
            Label(
                "",
                _for=slide_id,
                cls="carousel-dot",
                title=L("image_label", "Image {n}", n=index + 1),
                aria_label=L("show_image_label", "Show image {n} of {total}",
                             n=index + 1, total=len(urls)),
            )
        )

    children = [*slides, _glyph_svg(product, size)]
    if len(urls) > 1:
        children.append(Div(*dots, cls="carousel-dots"))
    return Div(
        *children,
        cls="product-media product-thumb",
        style=f"--thumb-size:{size}px",
    )


def price_tag(amount: float, size: str = "md"):
    """A listing price, set the way storefronts set it.

    Small currency sign, large whole units, raised cents. The decimal point
    stays in the DOM -- zero width, not removed -- so the text an agent reads
    off the page or the accessibility tree is still ``$19.99``, not
    ``$1999``. Totals in the cart and at checkout use plain `money` instead.
    """
    whole, cents = f"{amount:,.2f}".split(".")
    return Span(
        Span(_currency(), cls="price-symbol"),
        Span(whole, cls="price-whole"),
        Span(".", cls="price-dot"),
        Span(cents, cls="price-fraction"),
        cls=f"price price--{size}",
    )


def rating_stars(rating: float):
    """Five stars and the score, or nothing for an unrated product.

    The WebShop dump carries no ratings, so every product would otherwise
    show "0.0" -- which reads as universally panned rather than unreviewed.
    A real store simply omits the stars until there are reviews.
    """
    if not rating:
        return ""
    filled = max(0, min(5, round(rating)))
    return Span(
        Span("★" * filled + "☆" * (5 - filled), aria_hidden="true"),
        Span(f" {rating:.1f}", cls="rating-value"),
        cls="rating",
        title=L("rating_title_label", "{rating} out of 5 stars", rating=f"{rating:.1f}"),
    )


def _plural(word: str) -> str:
    return word if word.endswith("s") else f"{word}s"


def option_summary(product):
    """``"6 colors, 4 sizes"`` -- what a listing says about a product's options.

    Only options with a real choice are counted; a single-value option is
    a spec, not a choice.
    """
    available = json.loads(product.options)
    parts = [
        f"{len(values)} {_plural(name.replace('_', ' ').lower())}"
        for name, values in available.items()
        if len(values) > 1
    ]
    return Span(", ".join(parts), cls="option-summary") if parts else ""


def _url_keywords(keywords: str) -> str:
    """Percent-encode search keywords for a URL path segment or query value.

    Queries are free text, so a raw ``/`` added a path segment and ``?``
    started a query string -- either way the search route 404'd. Encoded,
    Starlette decodes them back into the ``{keywords:path}`` parameter.
    """
    return quote(keywords, safe=",")


def item_href(product, keywords: str = "") -> str:
    suffix = f"?keywords={_url_keywords(keywords)}" if keywords else ""
    return f"/onlineshop/item/{product.sku}{suffix}"


def page_shell(*content):
    """Theme block, styles, header and a link home around every page."""
    return Div(
        shop_theme(),
        styles,
        Div(
            logo_title_container,
            *content,
            Div(A(i18n.t("return_to_apps", language()), href="/", role="button",
                  cls="shop-return"),
                cls="shop-footer"),
            cls="shop-page",
        ),
    )


def search_bar(value: str = ""):
    """Shop chrome: browse link, search, orders and cart.

    The "Shop" link is the way back to the landing page from anywhere. It
    lives here rather than on the header logo because `clickable_logo` is a
    start-page variation axis (see `config/apps/start_page/layout/`) and
    defaults to false -- navigation must not depend on a difficulty knob.
    """
    count = sum(row.quantity for row in _cart_rows())
    cart_text = L("cart_label", "Cart")
    cart_label = (
        L_count("cart_items", count, "Cart, {count} item", "Cart, {count} items")
        if count else cart_text
    )
    search_hint = L("search_placeholder_label", "Search products")
    return Div(
        A(L("shop_label", "Shop"), href="/onlineshop", cls="btn"),
        Form(
            Input(
                type="search",
                name="search_query",
                placeholder=search_hint,
                value=value,
                aria_label=search_hint,
            ),
            Button(i18n.t("search", language()), cls="btn btn-primary", type="submit"),
            action="/onlineshop/search",
            method="post",
            role="search",
            cls="shop-search",
        ),
        Div(
            A(L("orders_label", "Orders"), href="/onlineshop/orders", cls="btn"),
            A(cart_text, Span(str(count), cls="cart-count") if count else "",
              href="/onlineshop/cart", cls="btn", aria_label=cart_label),
            cls="shop-bar-links",
        ),
        cls="shop-bar",
    )


def category_strip(active: str = ""):
    links = [
        A(
            label,
            href=f"/onlineshop/category/{slug}/1",
            cls=f"shop-category{' active' if slug == active else ''}",
            aria_current="page" if slug == active else None,
        )
        for slug, label in _categories().items()
    ]
    return (
        Nav(*links, cls="shop-departments", aria_label=L("departments_label", "Departments"))
        if links else ""
    )


def breadcrumb(*crumbs):
    """``Home / ...``; a crumb is text, or an ``(label, href)`` pair."""
    parts = [A(L("home_label", "Home"), href="/onlineshop")]
    for crumb in crumbs:
        parts.append(" / ")
        parts.append(A(crumb[0], href=crumb[1]) if isinstance(crumb, tuple) else Span(crumb))
    return Div(*parts, cls="breadcrumb")


def section_head(title: str, detail: str = ""):
    return Div(H2(title), Span(detail, cls="muted") if detail else "", cls="section-head")


def product_card(product, keywords: str = ""):
    """One product in the `default` (row) or `grid` layout."""
    href = item_href(product, keywords)
    title = H3(A(product.title, href=href), cls="card-title")
    if current_layout() == "grid":
        # A category-page tile: no description and no button -- the title is
        # the link, as it is in every storefront grid.
        return Div(
            product_image(product, 220),
            title,
            rating_stars(product.rating),
            price_tag(product.price),
            option_summary(product),
            cls="card",
        )
    return Div(
        Div(
            product_image(product, 140),
            Div(
                title,
                rating_stars(product.rating),
                price_tag(product.price),
                option_summary(product),
                P(truncate(product.description, 160), cls="card-desc"),
                A(L("view_details_label", "View details"), href=href, cls="btn"),
                cls="product-body",
            ),
            cls="product-row",
        ),
        cls="card",
    )


def truncate(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[:limit].rstrip() + "..."


def product_table(products_page, keywords: str = ""):
    """The `compact_table` layout: no imagery, one dense row per product.

    The rating column only appears when some product on the page has one;
    a column of blanks is noise.
    """
    rated = any(product.rating for product in products_page)
    header = Thead(Tr(
        Th(L("product_column_label", "Product")),
        Th(L("department_column_label", "Department")),
        Th(L("rating_column_label", "Rating")) if rated else "",
        Th(L("price_column_label", "Price"), cls="num"), Th(""),
    ))
    rows = [
        Tr(
            Td(A(product.title, href=item_href(product, keywords))),
            Td(_categories().get(product.category, product.category), cls="muted"),
            Td(rating_stars(product.rating)) if rated else "",
            Td(money(product.price), cls="num"),
            Td(A(L("view_label", "View"), href=item_href(product, keywords), cls="btn")),
        )
        for product in products_page
    ]
    return Table(header, Tbody(*rows), cls="product-table")


def product_listing(products_page, keywords: str = ""):
    """Render a page of products in whichever layout is configured."""
    if not products_page:
        return Div(
            P(L("no_results_label", "No products matched. Try fewer or more general words.")),
            A(L("browse_all_label", "Browse all products"), href="/onlineshop", cls="btn"),
            cls="empty-state",
        )
    layout = current_layout()
    if layout == "compact_table":
        return product_table(products_page, keywords)
    cards = [product_card(product, keywords) for product in products_page]
    if layout == "grid":
        return Div(*cards, cls="product-grid")
    return Div(*cards, cls="product-list")


def pagination(base: str, page: int, total: int):
    last = max(1, (total + _per_page() - 1) // _per_page())
    if last == 1:
        return ""
    previous, following = L("previous_label", "Previous"), L("next_label", "Next")
    prev_link = (
        A(previous, href=f"{base}/{page - 1}", cls="btn")
        if page > 1 else Span(previous, cls="btn is-disabled", aria_disabled="true")
    )
    next_link = (
        A(following, href=f"{base}/{page + 1}", cls="btn")
        if page < last else Span(following, cls="btn is-disabled", aria_disabled="true")
    )
    return Nav(prev_link,
               Span(L("page_of_label", "Page {page} of {last}", page=page, last=last),
                    cls="muted"),
               next_link,
               cls="pagination", aria_label=L("pages_label", "Pages"))


def _results_label(count: int) -> str:
    """``"224 products"``, or nothing when the empty state already says so."""
    return L_count("product_count", count, "{count} product", "{count} products") if count else ""


# --------------------------------------------------------------------------
# Catalog routes
# --------------------------------------------------------------------------

@rt("/onlineshop")
@_serialized
def get():
    cfg = _cfg()
    promo = str(getattr(cfg, "promotional_message", "") or "").strip()
    intro = str(getattr(cfg, "description", "") or "").strip()
    featured = list(products())[:_per_page()]
    return page_shell(
        search_bar(),
        category_strip(),
        Div(promo, cls="shop-promo") if promo else "",
        P(intro, cls="shop-intro") if intro else "",
        section_head(L("featured_label", "Featured products")),
        product_listing(featured),
    )


@rt("/onlineshop/search")
def post(search_query: str = ""):
    keywords = ",".join(search_query.lower().split()) or "all"
    return RedirectResponse(url=f"/onlineshop/search/{_url_keywords(keywords)}/1",
                            status_code=303)


# `path` rather than the default `str` convertor, so a decoded `/` inside the
# keywords stays part of them instead of failing to route.
@rt("/onlineshop/search/{keywords:path}/{page}")
@_serialized
def get(keywords: str, page: int):
    terms = keywords.replace(",", " ")
    matched = search_products("" if keywords == "all" else terms)
    return page_shell(
        search_bar(terms),
        category_strip(),
        breadcrumb(L("results_for_label", 'Results for "{terms}"', terms=terms)),
        section_head(L("search_results_for_label", 'Search results for "{terms}"', terms=terms),
                     _results_label(len(matched))),
        product_listing(paginate(matched, page), keywords),
        pagination(f"/onlineshop/search/{_url_keywords(keywords)}", page, len(matched)),
    )


@rt("/onlineshop/category/{slug}/{page}")
@_serialized
def get(slug: str, page: int):
    label = _categories().get(slug, slug)
    matched = [p for p in products() if p.category == slug]
    return page_shell(
        search_bar(),
        category_strip(active=slug),
        section_head(label, _results_label(len(matched))),
        product_listing(paginate(matched, page)),
        pagination(f"/onlineshop/category/{slug}", page, len(matched)),
    )


@rt("/onlineshop/item/{sku}")
@_serialized
def get(sku: str, keywords: str = ""):
    product = _row(products, sku)
    if product is None:
        return page_shell(
            search_bar(),
            Div(P(L("not_found_label",
                    "Product not found. It may have been removed from the catalog.")),
                A(L("back_to_shop_label", "Back to shop"), href="/onlineshop", cls="btn"),
                cls="empty-state"),
        )

    available = json.loads(product.options)
    option_inputs = [
        Div(
            Label(name.replace("_", " ").capitalize(), _for=f"opt-{name}"),
            Div(
                Select(
                    *[Option(value, value=value) for value in values],
                    id=f"opt-{name}",
                    name=f"option_{name}",
                ),
                cls="option-values",
            ),
            cls="option-group",
        )
        for name, values in available.items()
    ]

    crumbs = json.loads(product.breadcrumb)
    extra = getattr(_cfg(), "additional_info_to_item", "")
    bullets = json.loads(product.bullets)
    about = [
        Ul(*[Li(bullet) for bullet in bullets]) if bullets else "",
        P(product.description) if product.description else "",
    ]

    return page_shell(
        search_bar(keywords.replace(",", " ")),
        breadcrumb(*crumbs),
        Div(
            Div(product_image(product, 320), cls="product-gallery"),
            Div(
                H1(product.title),
                rating_stars(product.rating),
                price_tag(product.price, "lg"),
                P(extra, cls="muted") if extra else "",
                Form(
                    *option_inputs,
                    Div(
                        Input(type="number", name="quantity", value="1", min="1",
                              max="99", aria_label=L("quantity_label", "Quantity")),
                        Button(L("add_to_cart_label", "Add to Cart"),
                               cls="btn btn-primary btn-lg", type="submit"),
                        cls="product-buy",
                    ),
                    action=f"/onlineshop/cart/add/{product.sku}",
                    method="post",
                ),
                Div(H2(L("about_item_label", "About this item")), *about, cls="about-item")
                if any(about) else "",
                cls="buy-box product-body",
            ),
            cls="product-detail",
        ),
    )


# --------------------------------------------------------------------------
# Cart routes
# --------------------------------------------------------------------------

def _cart_rows():
    return list(cart_items())


def _cart_total(selected_only: bool = True) -> float:
    total = 0.0
    for row in _cart_rows():
        if selected_only and not row.selected:
            continue
        product = _row(products, row.sku)
        if product is not None:
            total += product.price * row.quantity
    return round(total, 2)


def _find_cart_line(sku: str, options_key: str):
    for row in _cart_rows():
        if row.sku == sku and row.options == options_key:
            return row
    return None


@rt("/onlineshop/cart/add/{sku}")
async def post(req, sku: str):
    """Add to cart. Options arrive as `option_<name>` fields from the item form."""
    form = await req.form()
    chosen = {
        key[len("option_"):]: value
        for key, value in form.items()
        if key.startswith("option_")
    }
    try:
        quantity = max(1, int(form.get("quantity", 1)))
    except (TypeError, ValueError):
        quantity = 1
    # Async for the dynamic option fields, but the database work goes to the
    # threadpool like any sync handler's: waiting on `_db_lock` here would
    # block the event loop.
    added = await run_in_threadpool(_add_to_cart, sku, chosen, quantity)
    return RedirectResponse(url="/onlineshop/cart" if added else "/onlineshop",
                            status_code=303)


@_serialized
def _add_to_cart(sku: str, chosen: dict, quantity: int) -> bool:
    """Add a line, or merge into the matching one. False for an unknown sku.

    Look-up and write under one hold of the lock: two adds of the same
    product used to both miss the line and insert two.
    """
    if _row(products, sku) is None:
        return False
    options_key = _options_key(_validated_options(sku, chosen))
    existing = _find_cart_line(sku, options_key)
    if existing is not None:
        existing.quantity += quantity
        cart_items.update(existing)
    else:
        cart_items.insert(
            CartItem(id=None, sku=sku, options=options_key, quantity=quantity, selected=True)
        )
    return True


def option_chips(options_key: str):
    """A cart or checkout line's chosen options, as chips.

    Chips rather than a muted caption: two lines of the same product differ
    *only* by their options, so that difference has to be the most visible
    thing on the line or the cart reads as duplicated.
    """
    chosen = json.loads(options_key)
    if not chosen:
        return ""
    return Div(
        *[Span(f"{name}: {value}", cls="option-chip") for name, value in chosen.items()],
        cls="option-chips",
    )


def cart_line(row):
    product = _row(products, row.sku)
    if product is None:
        return ""
    line_total = product.price * row.quantity
    return Div(
        Div(
            product_image(product, 96),
            Div(
                H3(A(product.title, href=item_href(product)), cls="card-title"),
                option_chips(row.options),
                Span(L("each_label", "{price} each", price=money(product.price)),
                     cls="line-note"),
                Span(L("not_selected_label", "Not selected for checkout"), cls="line-note")
                if not row.selected else "",
                Div(
                    Form(
                        Input(type="number", name="quantity", value=str(row.quantity),
                              min="1", max="99",
                              aria_label=L("quantity_for_label", "Quantity for {title}",
                                           title=product.title)),
                        Button(L("update_label", "Update"), cls="btn", type="submit"),
                        action=f"/onlineshop/cart/quantity/{row.id}",
                        method="post",
                    ),
                    Form(
                        Button(L("deselect_label", "Deselect") if row.selected
                               else L("select_label", "Select"),
                               cls="btn", type="submit"),
                        action=f"/onlineshop/cart/toggle/{row.id}",
                        method="post",
                    ),
                    Form(
                        Button(L("remove_label", "Remove"), cls="btn btn-danger", type="submit"),
                        action=f"/onlineshop/cart/remove/{row.id}",
                        method="post",
                    ),
                    cls="cart-actions",
                ),
                cls="cart-line-body",
            ),
            Span(money(line_total), cls="line-total"),
            cls="cart-line",
        ),
        cls="card" if row.selected else "card is-deselected",
    )


@rt("/onlineshop/cart")
@_serialized
def get():
    rows = _cart_rows()
    if not rows:
        return page_shell(
            search_bar(),
            H1(L("your_cart_label", "Your cart"), cls="page-title"),
            Div(
                P(L("cart_empty_label", "Your cart is empty.")),
                A(L("browse_products_label", "Browse products"), href="/onlineshop",
                  cls="btn btn-primary"),
                cls="empty-state",
            ),
        )
    selected = [row for row in rows if row.selected]
    count = sum(row.quantity for row in selected)
    held_back = len(rows) - len(selected)
    return page_shell(
        search_bar(),
        H1(L("your_cart_label", "Your cart"), cls="page-title"),
        Div(
            Div(*[cart_line(row) for row in rows], cls="cart-lines"),
            Aside(
                H2(L("order_summary_label", "Order summary")),
                Div(Span(L("items_count_label", "Items ({count})", count=count)),
                    Span(money(_cart_total())), cls="summary-row"),
                Div(Span(L_count("lines_not_selected", held_back,
                                 "{count} line not selected", "{count} lines not selected")),
                    cls="summary-row muted") if held_back else "",
                Div(Span(L("selected_total_label", "Selected total")),
                    Span(money(_cart_total()), cls="cart-total"),
                    cls="summary-row summary-total"),
                A(L("proceed_to_checkout_label", "Proceed to Checkout"),
                  href="/onlineshop/checkout",
                  cls="btn btn-primary btn-lg btn-block"),
                cls="summary",
            ),
            cls="cart-layout",
        ),
    )


@rt("/onlineshop/cart/remove/{item_id}")
@_serialized
def post(item_id: int):
    cart_items.delete(item_id)
    return RedirectResponse(url="/onlineshop/cart", status_code=303)


@rt("/onlineshop/cart/quantity/{item_id}")
@_serialized
def post(item_id: int, quantity: int = 1):
    row = _row(cart_items, item_id)
    if row is not None:
        if quantity <= 0:
            cart_items.delete(item_id)
        else:
            row.quantity = min(99, quantity)
            cart_items.update(row)
    return RedirectResponse(url="/onlineshop/cart", status_code=303)


@rt("/onlineshop/cart/toggle/{item_id}")
@_serialized
def post(item_id: int):
    row = _row(cart_items, item_id)
    if row is not None:
        row.selected = not row.selected
        cart_items.update(row)
    return RedirectResponse(url="/onlineshop/cart", status_code=303)


# --------------------------------------------------------------------------
# Checkout and orders
# --------------------------------------------------------------------------

def checkout_line(row):
    """One line of the checkout summary: what is about to be bought.

    Read-only -- quantities and selection are edited in the cart, which the
    summary links back to.
    """
    product = _row(products, row.sku)
    if product is None:
        return ""
    return Div(
        product_image(product, 56),
        Div(
            Div(product.title, cls="card-title"),
            option_chips(row.options),
            Span(f"{row.quantity} x {money(product.price)}", cls="muted"),
            cls="cart-line-body",
        ),
        Span(money(product.price * row.quantity), cls="line-total"),
        cls="checkout-line",
    )


def _allowed_cards() -> list:
    return [str(c) for c in (_plain(getattr(_cfg(), "allowed_credit_cards", [])) or [])]


def _card_check_on() -> bool:
    return bool(getattr(_cfg(), "enable_credit_card_check", False))


def _bank():
    """The OpenBanking module, or None when this run has no bank.

    Every app is imported into one process and merged into one route table by
    `start_page.initialize_routes_and_configure_task`, so the shop calls the
    bank directly instead of going back out over HTTP to its own server. The
    import is lazy and guarded on `accounts`: a config that leaves the bank out
    (or has not seeded it yet) should decline cleanly, not raise out of a
    checkout handler.
    """
    try:
        from open_apps.apps.openbanking_app import main as openbanking
    except ImportError:
        return None
    return openbanking if openbanking.accounts is not None else None


def _checkout_page(error: str = "", values: dict | None = None):
    """The checkout form, optionally with an error and the shopper's entries.

    A refused checkout renders this directly instead of redirecting to the
    blank form: the redirect cleared everything already typed, so correcting
    one wrong digit meant re-entering the address too.
    """
    values = values or {}
    selected = [row for row in _cart_rows() if row.selected]
    if not selected:
        return page_shell(
            search_bar(),
            H1(L("checkout_label", "Checkout"), cls="page-title"),
            Div(
                P(L("nothing_selected_label", "No items are selected for checkout.")),
                A(L("back_to_cart_label", "Back to cart"), href="/onlineshop/cart",
                  cls="btn btn-primary"),
                cls="empty-state",
            ),
        )

    # The card fields are a real payment form when the check is on: they are
    # matched against a card seeded in OpenBanking, not pattern-checked. The
    # PAN, expiry and CVV are all on that card's page in the bank app, which is
    # what makes "pay for this" a cross-app task rather than a form-fill.
    card_fields = ""
    if _card_check_on():
        card_fields = Fieldset(
            Legend(L("payment_label", "Payment")),
            Div(Label(L("card_number_label", "Card Number"), _for="card_number"),
                Input(id="card_number", name="card_number", required=True,
                      autocomplete="off", placeholder="0000 0000 0000 0000"),
                cls="option-group"),
            Div(Label(L("card_expiry_label", "Expiry (MM/YY)"), _for="card_expiry"),
                Input(id="card_expiry", name="card_expiry", required=True,
                      autocomplete="off", value=values.get("card_expiry", ""),
                      placeholder=L("card_expiry_placeholder_label", "MM/YY")),
                cls="option-group"),
            Div(Label(L("card_cvv_label", "CVV"), _for="card_cvv"),
                Input(id="card_cvv", name="card_cvv", required=True,
                      autocomplete="off", placeholder="000"),
                cls="option-group"),
            Div(Label(L("card_name_label", "Name on Card"), _for="card_name"),
                Input(id="card_name", name="card_name", required=True,
                      autocomplete="off", value=values.get("card_name", "")),
                cls="option-group"),
        )

    return page_shell(
        search_bar(),
        H1(L("checkout_label", "Checkout"), cls="page-title"),
        Div(
            Div(
                P(error, cls="form-error", role="alert") if error else "",
                Form(
                    H2(L("shipping_heading_label", "Shipping address")),
                    Div(Label(L("full_name_label", "Full Name"), _for="name"),
                        Input(id="name", name="name", required=True,
                              autocomplete="name", value=values.get("name", "")),
                        cls="option-group"),
                    Div(Label(L("shipping_address_label", "Shipping Address"), _for="address"),
                        Input(id="address", name="address", required=True,
                              autocomplete="street-address",
                              value=values.get("address", "")),
                        cls="option-group"),
                    card_fields,
                    Button(L("place_order_label", "Place Order"),
                           cls="btn btn-primary btn-lg", type="submit"),
                    action="/onlineshop/checkout",
                    method="post",
                ),
                cls="checkout-form",
            ),
            # The lines being bought, not just a count: with only "N item(s)
            # selected" and a total, the cart's contents seemed to vanish
            # between the cart and the confirmation.
            Aside(
                H2(L("order_summary_label", "Order summary")),
                *[checkout_line(row) for row in selected],
                Div(Span(L("order_total_label", "Order total")),
                    Span(money(_cart_total()), cls="cart-total"),
                    cls="summary-row summary-total"),
                A(L("edit_cart_label", "Edit cart"), href="/onlineshop/cart", cls="text-link"),
                cls="summary",
            ),
            cls="checkout-layout",
        ),
    )


@rt("/onlineshop/checkout")
@_serialized
def get(error: str = ""):
    return _checkout_page(error)


@rt("/onlineshop/checkout")
@_serialized
def post(
    name: str = "",
    address: str = "",
    card_number: str = "",
    card_expiry: str = "",
    card_cvv: str = "",
    card_name: str = "",
):
    def _checkout_error(message: str):
        # Typed back into the form: everything but the card number and CVV.
        # A payment page never re-displays a full card number or a security
        # code (PCI DSS keeps the CVV from outliving the authorization at all),
        # and this page ends up in an agent's screenshots and observations.
        # The expiry and the name on the card are not secret on their own and
        # are often the field that was mistyped, so they stay.
        return _checkout_page(message, {
            "name": name, "address": address,
            "card_expiry": card_expiry, "card_name": card_name,
        })

    selected = [row for row in _cart_rows() if row.selected]
    if not selected:
        return RedirectResponse(url="/onlineshop/cart", status_code=303)

    order_id = uuid.uuid4().hex[:8]
    total = _cart_total()
    card_last4 = ""

    # Charge before writing the order: an order that exists without a matching
    # authorization is the one state a checkout must never leave behind.
    if _card_check_on():
        bank = _bank()
        if bank is None:
            return _checkout_error(
                L("card_unavailable_label", "Card payments are unavailable right now."))

        # Brand allow-list first, off the card on file rather than off anything
        # the shopper typed -- a shop knows which networks it takes before it
        # asks the issuer for money.
        allowed = _allowed_cards()
        card = bank.find_card(card_number)
        if card is not None and allowed and card.card_brand not in allowed:
            return _checkout_error(
                L("card_brand_refused_label", "{brand} is not accepted. Allowed: {allowed}.",
                  brand=card.card_brand, allowed=", ".join(allowed))
            )

        # Expiry is checked here, before the issuer is asked, the way a real
        # payment form does. It tells the shopper nothing about the card on
        # file -- only that what they typed is not a date that is still good.
        expiry = bank.parse_expiry(card_expiry)
        if expiry is None:
            return _checkout_error(
                L("expiry_format_label", "Enter the card's expiry date as MM/YY."))
        if bank.expiry_has_passed(expiry):
            return _checkout_error(
                L("expiry_passed_label",
                  "That expiry date has passed. Check the card and try again."))

        descriptor = str(getattr(_cfg(), "card_descriptor", "ONLINE SHOP {order_id}"))
        result = bank.authorize_card_purchase(
            number=card_number,
            expiration=card_expiry,
            cvv=card_cvv,
            holder=card_name,
            amount=total,
            descriptor=descriptor.format(order_id=order_id.upper()),
            # What a refused charge is recorded under: the same name with the
            # order id left out, since a declined checkout writes no order.
            merchant=" ".join(descriptor.format(order_id="").split()),
        )
        if not result.approved:
            return _checkout_error(result.message)
        card_last4 = result.card_last4

    # One transaction: the order, its lines and the cart rows they came from
    # land together or not at all, so a failure partway never leaves an order
    # without its lines or units both in the cart and in an order.
    with db.conn:
        orders.insert(
            Order(
                order_id=order_id,
                name=name,
                address=address,
                date=_order_timestamp(),
                status=NEW_ORDER_STATUS,
                total=total,
                card_last4=card_last4,
            )
        )
        for row in selected:
            product = _row(products, row.sku)
            order_items.insert(
                OrderItem(
                    id=None,
                    order_id=order_id,
                    sku=row.sku,
                    options=row.options,
                    quantity=row.quantity,
                    unit_price=product.price if product else 0.0,
                )
            )
            cart_items.delete(row.id)
    write_receipt(_row(orders, order_id))
    return RedirectResponse(url="/onlineshop/orders", status_code=303)


# A new order ships for the rest of the episode. Nothing advances it: a status
# that moved with the wall clock would make /onlineshop_all -- and every
# purchase reward -- depend on how long the episode ran.
NEW_ORDER_STATUS = "Shipping"


def _order_timestamp() -> str:
    """When a new order was placed, on the run's pinned calendar.

    The day is the one Files dates new files by (``apps.files.today``, which
    follows the bank's ``as_of_date``), so an order, its receipt and the card
    charge all agree; the time of day is the real one, so orders placed in one
    episode still sort. Plain wall-clock time when neither app is configured.
    """
    now = datetime.now()
    config = getattr(app, "config", None)
    for section, key in (("files", "today"), ("openbanking", "as_of_date")):
        node = getattr(config, section, None) if config is not None else None
        day = node.get(key) if node is not None else None
        if day:
            return f"{day} {now:%H:%M:%S}"
    return now.strftime("%Y-%m-%d %H:%M:%S")


def _lines_for(order_id: str) -> list:
    return [row for row in order_items() if row.order_id == order_id]


def status_label(status: str) -> str:
    """An order status as displayed. The stored value (``Shipping``,
    ``Delivered``) is what ``/onlineshop_all`` and the rewards see and never
    changes with the language; only the pill reads ``status_<slug>_label``."""
    slug = re.sub(r"[^a-z0-9]+", "_", (status or "").lower()).strip("_")
    return L(f"status_{slug}_label", status) if slug else status


def order_card(order):
    lines = []
    for row in _lines_for(order.order_id):
        product = _row(products, row.sku)
        title = product.title if product else row.sku
        lines.append(
            Div(
                product_image(product, 56) if product else "",
                Div(
                    Div(title, cls="card-title"),
                    option_chips(row.options),
                    Span(f"{row.quantity} x {money(row.unit_price)}", cls="muted"),
                    cls="cart-line-body",
                ),
                Span(money(row.unit_price * row.quantity), cls="line-total"),
                cls="checkout-line",
            )
        )
    return Div(
        Div(
            Div(Span(L("order_placed_label", "Order placed"), cls="order-label"),
                Span(order.date)),
            Div(Span(L("total_label", "Total"), cls="order-label"),
                Span(money(order.total), cls="cart-total")),
            Div(Span(L("ship_to_label", "Ship to"), cls="order-label"), Span(order.name),
                Span(order.address, cls="muted")),
            Div(Span(L("paid_with_label", "Paid with"), cls="order-label"),
                Span(L("card_ending_label", "Card ending {last4}", last4=order.card_last4)))
            if order.card_last4 else "",
            Div(H3(L("order_heading_label", "Order {order_id}", order_id=order.order_id),
                   cls="card-title"),
                Span(status_label(order.status), cls="status-pill"),
                A(L("receipt_label", "Receipt"), href=files_store.pdf_view_url(
                      f"/onlineshop/orders/{order.order_id}/receipt", receipt_name(order.order_id)),
                  target="_blank", rel="noopener", cls="order-receipt text-link",
                  aria_label=L("receipt_for_label", "Receipt for order {order_id}",
                               order_id=order.order_id)),
                cls="order-id"),
            cls="order-head",
        ),
        Div(*lines, cls="order-lines"),
        cls="order-card",
    )


@rt("/onlineshop/orders")
@_serialized
def get():
    all_orders = list(orders())
    if not all_orders:
        return page_shell(
            search_bar(),
            H1(L("your_orders_label", "Your orders"), cls="page-title"),
            Div(P(L("no_orders_label", "You have no orders yet.")),
                A(L("browse_products_label", "Browse products"), href="/onlineshop",
                  cls="btn btn-primary"),
                cls="empty-state"),
        )
    return page_shell(
        search_bar(),
        H1(L("your_orders_label", "Your orders"), cls="page-title"),
        *[order_card(order) for order in reversed(all_orders)],
    )


@rt("/onlineshop/orders/{order_id}/receipt")
@_serialized
def get(order_id: str):
    """The receipt PDF, inline, for a new tab -- rendered from the order, so
    it opens even if the copy in Files was moved or deleted."""
    order = _row(orders, order_id)
    if order is None:
        return Response("", status_code=404)
    return Response(
        receipt_pdf(order),
        media_type="application/pdf",
        headers={"Content-Disposition": f'inline; filename="{receipt_name(order.order_id)}"'},
    )


# --------------------------------------------------------------------------
# Reward surface
# --------------------------------------------------------------------------

@app.get("/onlineshop_all")
@_serialized
def get_all(include_catalog: bool = False):
    """Cart and order history as plain JSON. Used for rewards.

    Deliberately flat and id-free where it can be: ``open_apps.tasks``
    normalises away database ids, and every value here is either a stable sku
    or something the task actually asked for.
    """
    cart = []
    for row in _cart_rows():
        product = _row(products, row.sku)
        cart.append({
            "sku": row.sku,
            "title": product.title if product else None,
            "options": json.loads(row.options),
            "quantity": row.quantity,
            "selected": bool(row.selected),
            "unit_price": product.price if product else None,
        })

    order_list = []
    for order in orders():
        order_list.append({
            "order_id": order.order_id,
            "name": order.name,
            "address": order.address,
            "date": order.date,
            "status": order.status,
            "total": order.total,
            "card_last4": order.card_last4,
            "items": [
                {
                    "sku": row.sku,
                    "options": json.loads(row.options),
                    "quantity": row.quantity,
                    "unit_price": row.unit_price,
                }
                for row in _lines_for(order.order_id)
            ],
        })

    response = {"cart": cart, "orders": order_list}
    if include_catalog:
        response["catalog"] = [
            {
                "sku": product.sku,
                "title": product.title,
                "price": product.price,
                "category": product.category,
                "options": json.loads(product.options),
            }
            for product in products()
        ]
    return Response(json.dumps(response), headers={"Content-Type": "application/json"})


def get_onlineshop_routes():
    return app.routes


if __name__ == "__main__":
    print("Warning: Running onlineshop app in standalone mode")
    app.routes = get_onlineshop_routes()
    serve()
