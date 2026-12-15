/*
 * Copyright (c) Meta Platforms, Inc. and affiliates.
 * All rights reserved.
 * This source code is licensed under the license found in the
 * LICENSE file in the root directory of this source tree.
 */

/*
 * <openapps-leaderboard src="..."> -- the results page of
 * `uv run -m open_apps.results_preview` (open_apps/results_preview/document.py
 * writes its data): a table of models ranked by task success with step and
 * task totals, and a page per model (click its name) with absolute numbers,
 * how its runs were configured and how to reproduce them, breakdowns by app
 * and layout, theme and device, and every episode's outcome. Every number
 * comes from that document; nothing is computed here except sort order and
 * formatting.
 *
 * Models still to come are faded TBA rows under the ranked ones: the
 * document's (`--tba`, and agents a recorded sweep names) plus any added with
 * the "Add model" control, which this browser keeps (localStorage, per tab).
 * A TBA row goes once a model of that name has runs.
 *
 * Framework-free and build-free: a shadow root with one stylesheet,
 * light/dark mirrored from <html class="dark">, and the view state (sort,
 * success format, token columns, open model and episode) in the URL hash so
 * a link reproduces it, in a saved copy too.
 *
 * Attributes (all optional):
 *   src         leaderboard.json URL (default: next to this script)
 *   suite       the tab to open when the URL does not pick one
 *   media-base  where screenshots and recordings are served (the preview
 *               server sets it; a relative path or same-origin URL). Without
 *               it the model page says how many there are and where to look.
 *   scheme      light | dark (default: follow <html class="dark">)
 *
 * The data is still treated as data: text only ever goes through
 * textContent, and the only links are in-page hash links and media URLs
 * under media-base.
 */
(function () {
  "use strict";

  const SCRIPT_URL = (document.currentScript && document.currentScript.src) || location.href;
  const SVG_NS = "http://www.w3.org/2000/svg";

  // Table columns, in order. `better` is the direction a first click sorts
  // (best first). `total` reads row.details.totals[total], shown as `fmt`
  // (an int by default). `locked` columns always show; the rest are picked in
  // the Columns menu, starting from the ones marked `on`: success, how many
  // steps a pass and a failure take, and how many episodes back the rate.
  // Tasks is the same for every model in a full sweep, total steps follows
  // from episodes and steps, and tokens are missing for agents that do not
  // report them, so those start hidden. Every `description` is the header's
  // tooltip and the menu's note.
  // Steps are split by outcome: a pooled mean moves with the success rate
  // (passed episodes stop early, failed ones run toward max_steps).
  const COLUMNS = [
    { key: "rank", label: "Rank", kind: "rank", better: "asc", locked: true, description: "position by success rate, best first" },
    {
      key: "agent", label: "Model", kind: "agent", better: "asc", locked: true,
      description: "the agent that ran: a model with its prompt and action settings. Open it for breakdowns and examples",
    },
    {
      key: "success", label: "Success", kind: "rate", better: "desc", on: true,
      description: "share of scored episodes whose task check passed (cum_reward ≥ 1), with a 95% Wilson interval",
    },
    { key: "steps_passed", label: "Steps ✓", kind: "total", total: "steps_mean_success", fmt: "mean", better: "asc", on: true, description: "mean steps of the episodes that passed" },
    {
      key: "steps_failed", label: "Steps ✗", kind: "total", total: "steps_mean_failure", fmt: "mean", better: "asc", on: true,
      description: "mean steps of the episodes that failed: near max steps means it ran out of steps, well below means it stopped short",
    },
    { key: "total_steps", label: "Total steps", kind: "total", total: "steps", better: "asc", description: "steps summed across every run" },
    { key: "episodes", label: "Episodes", kind: "total", total: "episodes", better: "desc", on: true, description: "episodes scored: each task once per app variation and seed (re-runs of a cell count once; errored runs are left out)" },
    { key: "tasks", label: "Tasks", kind: "total", total: "tasks", better: "desc", description: "distinct tasks among the scored episodes" },
    { key: "tokens", label: "Tokens", kind: "total", total: "tokens_mean", fmt: "compact", better: "asc", description: "mean tokens (in + out) per episode, over the episodes whose agent reported them" },
  ];
  const DEFAULT_SORT = { key: "success", dir: "desc" };
  const DEFAULT_COLUMNS = COLUMNS.filter((c) => c.locked || c.on).map((c) => c.key);

  // The model page's breakdowns: [hash value, tab label, details.breakdowns key].
  const BREAKDOWNS = [
    ["app", "App & layout", "app"],
    ["theme", "Theme", "theme"],
    ["device", "Device", "device"],
  ];

  // Config-group names (an episode's app) as people say them.
  const APP_LABELS = {
    start_page: "Start page",
    todo: "Todo",
    calendar: "Calendar",
    messenger: "Messenger",
    contacts: "Contacts",
    maps: "Maps",
    code_editor: "Code editor",
    files: "Files",
    openbanking: "Open banking",
    onlineshop: "Online shop",
    ui_library: "UI library",
    "multi-app": "Multi-app",
    other: "Other",
  };

  // Why an episode ended (the record's termination reason), as a tag.
  const ENDINGS = {
    success: "Reached the goal",
    claim: "Claimed done",
    refusal: "Refused",
    max_steps: "Ran out of steps",
    error: "Errored",
    stopped: "Stopped",
  };

  // Where the "Add model" names are kept, per tab.
  const TBA_KEY = "openapps-leaderboard:tba:";

  const DASH = "—";

  function h(tag, props, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(props || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k === "style") el.style.cssText = v;
      else el.setAttribute(k, v === true ? "" : String(v));
    }
    for (const kid of kids.flat(Infinity)) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : String(kid));
    }
    return el;
  }

  function svg(tag, attrs, ...kids) {
    const el = document.createElementNS(SVG_NS, tag);
    for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, String(v));
    kids.forEach((kid) => el.append(kid));
    return el;
  }

  /** The OpenApps logomark (docs/assets/brand/logomark.svg), drawn here so
   *  the page stays one self-contained script. */
  function logomark() {
    const id = `oa-mark-${Math.random().toString(36).slice(2, 8)}`;
    return svg("svg", { viewBox: "0 0 28 28", width: 30, height: 30, class: "logomark", "aria-hidden": "true" },
      svg("defs", {},
        svg("linearGradient", { id, gradientUnits: "userSpaceOnUse", x1: 0, y1: 28, x2: 0, y2: 0 },
          svg("stop", { offset: "0%", "stop-color": "var(--accent)" }),
          svg("stop", { offset: "38%", "stop-color": "var(--mark)" }),
          svg("stop", { offset: "100%", "stop-color": "var(--mark)" }))),
      svg("g", { fill: "none", stroke: `url(#${id})`, "stroke-width": "4.114", "stroke-linecap": "round" },
        svg("path", { d: "M 6.749 23.565 A 11.993 11.993 0 1 1 21.351 23.565" }),
        svg("path", { d: "M 14.050 14.050 L 4.924 25.943" }),
        svg("path", { d: "M 14.050 14.050 L 23.176 25.943" })),
    );
  }

  const has = (obj, key) => obj != null && Object.prototype.hasOwnProperty.call(obj, key);
  const isNum = (v) => typeof v === "number" && Number.isFinite(v);
  const clamp01 = (v) => Math.min(1, Math.max(0, v));
  const srOnly = (text) => h("span", { class: "sr-only", text });
  const totalsOf = (row) => (row && row.details && row.details.totals) || null;
  const appLabel = (app) => APP_LABELS[app] || String(app || DASH).replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

  // -- formatting ------------------------------------------------------------

  function pct(rate, digits = 1) {
    return isNum(rate) ? `${(rate * 100).toFixed(digits)}%` : DASH;
  }

  /** Exact counts, grouped: totals are absolute numbers, not estimates. */
  function int(v) {
    return isNum(v) ? Math.round(v).toLocaleString("en-US") : DASH;
  }

  /** Compact counts for the narrow token columns (1.2M, 34.5k). */
  function compact(v) {
    if (!isNum(v)) return DASH;
    if (Math.abs(v) >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
    if (Math.abs(v) >= 1e4) return `${(v / 1e3).toFixed(1)}k`;
    return int(v);
  }

  const mean = (v) => (isNum(v) ? v.toFixed(1) : DASH);

  /** A small "i" for touch screens, where there is no hover: a tap shows the
   *  tooltip (the header's own button sorts). */
  function tipButton(label, text) {
    return h("button", { type: "button", class: "tip-btn", "aria-label": `About ${label}`, "data-tip": text }, "i");
  }

  /** A plain header cell with a tooltip: `[label, description, className]`. */
  function headCell([label, text, cls]) {
    return h("th", { scope: "col", class: cls || null },
      h("span", { class: "th-label", tabindex: text ? "0" : null, "data-tip": text || null, text: label }));
  }

  function deviceLabel(entry) {
    const vp = entry.viewport;
    return Array.isArray(vp) && vp.length === 2 ? `${entry.value} · ${vp[0]}×${vp[1]}` : String(entry.value);
  }

  // A local preview ranks every model it finds, complete or not
  // (open_apps.results_preview); its row lists the logs it read.
  const isLocal = (row) => Array.isArray(row.logs);

  /** The sortable value of a row for a column (null sorts last). */
  function sortValue(row, col) {
    switch (col.kind) {
      case "rank": return isNum(row.rank) ? row.rank : null;
      case "agent": return `${row.agent || ""} ${row.org || ""}`.toLowerCase();
      case "total": {
        const t = totalsOf(row);
        return t && isNum(t[col.total]) ? t[col.total] : null;
      }
      default: {
        const cell = row[col.key];
        return cell && isNum(cell.rate) ? cell.rate : null;
      }
    }
  }

  function sortRows(rows, key, dir) {
    const col = COLUMNS.find((c) => c.key === key) || COLUMNS[2];
    const sign = dir === "asc" ? 1 : -1;
    return rows
      .map((row, i) => ({ row, i, v: sortValue(row, col) }))
      .sort((a, b) => {
        if (a.v === null || b.v === null) {
          if (a.v !== b.v) return a.v === null ? 1 : -1; // missing data last, either way
        } else if (a.v !== b.v) {
          return (a.v < b.v ? -1 : 1) * sign;
        }
        return (a.row.rank || 0) - (b.row.rank || 0) || a.i - b.i;
      })
      .map((x) => x.row);
  }

  class OpenAppsLeaderboardElement extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: "open" });
      this.doc = null;
      this.resetView();
      this.writtenHash = null;
      this.onHashChange = this.onHashChange.bind(this);
      this.schemeObserver = new MutationObserver(() => this.syncScheme());
    }

    resetView() {
      this.suite = null;
      this.sort = { ...DEFAULT_SORT };
      this.float = false; // success as 0-1 instead of %
      this.cols = new Set(DEFAULT_COLUMNS); // columns shown
      this.model = null; // open model page (row id)
      this.by = BREAKDOWNS[0][0];
      this.examples = "mistakes";
      this.episode = null;
      this.showAll = false;
      this.adding = false; // the "Add model" form is open
    }

    connectedCallback() {
      this.syncScheme();
      this.schemeObserver.observe(document.documentElement, { attributes: true, attributeFilter: ["class"] });
      window.addEventListener("hashchange", this.onHashChange);
      window.addEventListener("popstate", this.onHashChange);
      const css = this.getAttribute("stylesheet") || SCRIPT_URL.replace(/\.js(\?.*)?$/, ".css");
      this.shadowRoot.replaceChildren(
        h("link", { rel: "stylesheet", href: new URL(css, document.baseURI).href }),
        (this.root = h("div", { class: "olb" }, this.header(),
          h("p", { class: "status-line", text: "Loading the leaderboard…" }))),
        (this.tipEl = h("div", { class: "tipbox", role: "tooltip", id: "olb-tip", hidden: true })),
      );
      this.tips();
      this.load();
    }

    /** One tooltip for every [data-tip] element: shown at once on hover or
     *  keyboard focus and on a tap, placed beside its element in the viewport
     *  (a popover inside the table would be clipped by its sideways scroll). */
    tips() {
      const sr = this.shadowRoot;
      let anchor = null;
      const hide = () => {
        if (anchor) anchor.removeAttribute("aria-describedby");
        anchor = null;
        this.tipEl.hidden = true;
      };
      const show = (el) => {
        if (!el || !el.isConnected) return hide();
        if (anchor && anchor !== el) anchor.removeAttribute("aria-describedby");
        anchor = el;
        el.setAttribute("aria-describedby", "olb-tip");
        this.tipEl.textContent = el.dataset.tip;
        this.tipEl.hidden = false;
        const r = el.getBoundingClientRect(), t = this.tipEl.getBoundingClientRect();
        const left = Math.min(Math.max(8, r.left + r.width / 2 - t.width / 2), innerWidth - t.width - 8);
        const below = r.bottom + 8 + t.height < innerHeight;
        this.tipEl.style.left = `${left}px`;
        this.tipEl.style.top = `${below ? r.bottom + 8 : r.top - t.height - 8}px`;
      };
      const target = (event) => event.target instanceof Element ? event.target.closest("[data-tip]") : null;
      sr.addEventListener("pointerover", (event) => { const el = target(event); if (el) show(el); });
      sr.addEventListener("pointerout", (event) => { const el = target(event); if (el && !el.contains(event.relatedTarget) && document.activeElement !== this) hide(); });
      sr.addEventListener("focusin", (event) => { const el = target(event); if (el) show(el); else hide(); });
      sr.addEventListener("focusout", (event) => { if (!event.relatedTarget || !target({ target: event.relatedTarget })) hide(); });
      sr.addEventListener("click", (event) => { const el = target(event); if (el && el.classList.contains("tip-btn")) (anchor === el && !this.tipEl.hidden ? hide() : show(el)); });
      sr.addEventListener("keydown", (event) => { if (event.key === "Escape") hide(); });
      window.addEventListener("scroll", hide, { passive: true });
    }

    disconnectedCallback() {
      this.schemeObserver.disconnect();
      window.removeEventListener("hashchange", this.onHashChange);
      window.removeEventListener("popstate", this.onHashChange);
    }

    /** Light or dark: an explicit `scheme` attribute, else the docs toggle. */
    syncScheme() {
      const explicit = this.getAttribute("scheme");
      const dark = explicit ? explicit === "dark" : document.documentElement.classList.contains("dark");
      this.dataset.scheme = dark ? "dark" : "light";
    }

    async load() {
      const attr = this.getAttribute("src");
      const url = new URL(attr || "leaderboard.json", attr ? document.baseURI : SCRIPT_URL);
      try {
        const response = await fetch(url);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        this.doc = await response.json();
        if (!this.doc || typeof this.doc.suites !== "object") throw new Error("no `suites` in the file");
      } catch (e) {
        this.root.replaceChildren(
          this.header(),
          h("p", { class: "status-line", role: "alert" },
            `Couldn't load the results from ${url.protocol === "data:" ? "the page" : url.pathname} (${e.message}). Render them with `,
            h("code", { text: "uv run -m open_apps.results_preview" }), "."),
        );
        return;
      }
      this.readHash();
      if (!this.suite) this.suite = this.defaultSuite();
      this.render();
    }

    suites() {
      return Object.keys(this.doc.suites).sort();
    }

    defaultSuite() {
      const names = this.suites();
      const wanted = this.getAttribute("suite");
      if (wanted && names.includes(wanted)) return wanted;
      return names.find((n) => (this.doc.suites[n].rows || []).length) || names[0] || null;
    }

    tab() {
      return (this.suite && this.doc.suites[this.suite]) || null;
    }

    findRow(id) {
      const tab = this.tab();
      return (tab && (tab.rows || []).find((r) => r.id === id)) || null;
    }

    // -- TBA rows -----------------------------------------------------------------

    /** Names added in this browser for the open tab. Storage can be off
     *  (private windows, some file:// pages): then they last until reload. */
    addedNames() {
      if (!this.added) this.added = new Map();
      if (!this.added.has(this.suite)) {
        let names = [];
        try {
          const raw = JSON.parse(localStorage.getItem(TBA_KEY + this.suite) || "[]");
          if (Array.isArray(raw)) names = raw.filter((n) => typeof n === "string" && n.trim());
        } catch (e) { /* no storage */ }
        this.added.set(this.suite, names);
      }
      return this.added.get(this.suite);
    }

    saveAdded(names) {
      this.added.set(this.suite, names);
      try { localStorage.setItem(TBA_KEY + this.suite, JSON.stringify(names)); } catch (e) { /* no storage */ }
    }

    /** The open tab's TBA entries, [{name, source}], without the ones that now
     *  have a row (by display name or agent config, ignoring case) or repeat. */
    tbaRows(tab) {
      const taken = new Set();
      for (const row of tab.rows || []) {
        [row.agent, row.id, ...(Array.isArray(row.aliases) ? row.aliases : [])]
          .filter(Boolean).forEach((n) => taken.add(String(n).toLowerCase()));
      }
      const entries = [];
      const add = (name, source) => {
        const key = String(name).trim().toLowerCase();
        if (!key || taken.has(key)) return;
        taken.add(key);
        entries.push({ name: String(name).trim(), source });
      };
      (Array.isArray(tab.tba) ? tab.tba : []).forEach((e) => e && add(e.name, e.source === "sweep" ? "sweep" : "listed"));
      this.addedNames().forEach((n) => add(n, "here"));
      return entries;
    }

    addModel(name) {
      const clean = String(name || "").trim();
      if (!clean) return;
      const names = this.addedNames();
      if (!names.some((n) => n.toLowerCase() === clean.toLowerCase())) this.saveAdded([...names, clean]);
      this.update({ adding: true }, ".add-model input");
    }

    removeModel(name) {
      this.saveAdded(this.addedNames().filter((n) => n.toLowerCase() !== name.toLowerCase()));
      this.update({}, ".add-model summary");
    }

    // -- URL hash: #suite=align_v1&sort=steps_passed&dir=asc&fmt=float&cols=success,tokens&model=<id>&by=theme&ex=successes&ep=3

    readHash() {
      const raw = location.hash.slice(1);
      // A plain #anchor (a heading link) is not view state.
      if (!raw.includes("=")) return;
      const params = new URLSearchParams(raw);
      const suite = params.get("suite");
      if (suite && has(this.doc.suites, suite)) this.suite = suite;
      const key = params.get("sort");
      if (key && COLUMNS.some((c) => c.key === key)) {
        const dir = params.get("dir");
        this.sort = { key, dir: dir === "asc" || dir === "desc" ? dir : COLUMNS.find((c) => c.key === key).better };
      }
      this.float = params.get("fmt") === "float";
      if (params.has("cols")) {
        const keys = new Set(params.get("cols").split(","));
        this.cols = new Set(COLUMNS.filter((c) => c.locked || keys.has(c.key)).map((c) => c.key));
      } else if (params.has("tokens")) { // links from before the Columns menu
        this.cols = new Set(DEFAULT_COLUMNS);
        if (params.get("tokens") !== "off") this.cols.add("tokens");
      }
      this.model = params.get("model");
      const by = params.get("by");
      if (BREAKDOWNS.some(([k]) => k === by)) this.by = by;
      const ex = params.get("ex");
      this.examples = ex === "successes" || ex === "errored" || ex === "actions" ? ex : "mistakes";
      const ep = Number(params.get("ep"));
      this.episode = params.has("ep") && Number.isInteger(ep) ? ep : null;
      this.showAll = params.get("all") === "1";
      this.writtenHash = raw;
    }

    /** The hash for the current view, with `changes` applied. */
    hashFor(changes = {}) {
      const v = {
        suite: this.suite, sort: this.sort, float: this.float, cols: this.cols, model: this.model,
        by: this.by, examples: this.examples, episode: this.episode, showAll: this.showAll, ...changes,
      };
      const params = new URLSearchParams();
      if (v.suite && v.suite !== this.defaultSuite()) params.set("suite", v.suite);
      if (v.sort.key !== DEFAULT_SORT.key || v.sort.dir !== DEFAULT_SORT.dir) {
        params.set("sort", v.sort.key);
        params.set("dir", v.sort.dir);
      }
      if (v.float) params.set("fmt", "float");
      const cols = COLUMNS.filter((c) => !c.locked && v.cols.has(c.key)).map((c) => c.key);
      if (cols.join(",") !== COLUMNS.filter((c) => c.on).map((c) => c.key).join(",")) params.set("cols", cols.join(",") || "none");
      if (v.model) {
        params.set("model", v.model);
        if (v.by !== BREAKDOWNS[0][0]) params.set("by", v.by);
        if (v.examples !== "mistakes") params.set("ex", v.examples);
        if (v.episode !== null) params.set("ep", String(v.episode));
        if (v.showAll) params.set("all", "1");
      }
      return params.toString();
    }

    /** Mirror the view into the URL. Opening or closing a model page is a
     *  new history entry (Back returns to the table); everything else
     *  replaces the current one. */
    writeHash(push = false) {
      const hash = this.hashFor();
      this.writtenHash = hash;
      const url = location.pathname + location.search + (hash ? "#" + hash : "");
      if (location.hash.slice(1) === hash) return;
      if (push) history.pushState(history.state, "", url);
      else history.replaceState(history.state, "", url);
    }

    onHashChange() {
      if (!this.doc || location.hash.slice(1) === this.writtenHash) return;
      const raw = location.hash.slice(1);
      if (raw && !raw.includes("=")) return; // an in-page anchor
      const wasModel = this.model;
      this.resetView();
      this.readHash();
      if (!this.suite) this.suite = this.defaultSuite();
      this.render();
      if (this.model && this.model !== wasModel) this.focus(".model-name");
      else if (!this.model && wasModel) this.focus(`[data-model="${CSS.escape(wasModel)}"]`);
    }

    // -- state changes -----------------------------------------------------------

    update(changes, focusSelector, push = false) {
      Object.assign(this, changes);
      this.writeHash(push);
      this.render();
      if (focusSelector) this.focus(focusSelector);
    }

    setSort(key) {
      const col = COLUMNS.find((c) => c.key === key);
      const sort = this.sort.key === key
        ? { key, dir: this.sort.dir === "asc" ? "desc" : "asc" }
        : { key, dir: col.better };
      this.update({ sort }, `[data-sort="${key}"]`);
    }

    setSuite(name, focus) {
      if (name === this.suite) return;
      this.update({ suite: name, model: null }, focus ? `[role="tab"][data-suite="${CSS.escape(name)}"]` : null);
    }

    openModel(id) {
      this.update({ model: id, by: BREAKDOWNS[0][0], examples: "mistakes", episode: null, showAll: false }, null, true);
      this.focus(".model-name");
      this.scrollIntoViewIfNeeded();
    }

    closeModel() {
      const id = this.model;
      this.update({ model: null, episode: null, showAll: false }, null, true);
      if (id) this.focus(`[data-model="${CSS.escape(id)}"]`);
    }

    scrollIntoViewIfNeeded() {
      const top = this.getBoundingClientRect().top;
      if (top < 0) this.scrollIntoView({ block: "start" });
    }

    focus(selector) {
      const el = this.shadowRoot.querySelector(selector);
      if (el) el.focus({ preventScroll: true });
    }

    // -- render -------------------------------------------------------------------

    header() {
      return h("header", { class: "head" },
        h("p", { class: "brand" }, logomark(), h("span", { class: "wordmark", text: "OpenApps" }),
          h("span", { class: "headline", role: "heading", "aria-level": "2", text: "Leaderboard" })),
        h("p", { class: "subtitle", text: "Task success" }),
      );
    }

    columns() {
      return COLUMNS.filter((c) => c.locked || this.cols.has(c.key));
    }

    /** Show or hide one column. */
    toggleColumn(key, on) {
      const cols = new Set(this.cols);
      if (on) cols.add(key);
      else cols.delete(key);
      this.update({ cols }, `[data-col="${key}"]`);
    }

    render() {
      const names = this.suites();
      const tab = this.tab();
      const row = this.model ? this.findRow(this.model) : null;
      const kids = [this.header()];
      if (row) {
        kids.push(this.modelPage(row, tab));
      } else {
        if (names.length > 1) kids.push(this.tabs(names));
        kids.push(tab ? this.panel(tab, names.length > 1) : this.empty());
      }
      kids.push(this.footnote());
      this.root.replaceChildren(...kids);
    }

    tabs(names) {
      const onKey = (event) => {
        const i = names.indexOf(this.suite);
        const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: names.length - 1 }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        this.setSuite(names[(next + names.length) % names.length], true);
      };
      return h("div", { class: "tabs", role: "tablist", "aria-label": "Suite", onkeydown: onKey },
        names.map((name) => {
          const selected = name === this.suite;
          const n = (this.doc.suites[name].rows || []).length;
          return h("button", {
            class: "tab", role: "tab", type: "button", id: `tab-${name}`, "data-suite": name,
            "aria-selected": selected ? "true" : "false", "aria-controls": "suite-panel",
            tabindex: selected ? "0" : "-1", onclick: () => this.setSuite(name, false),
          }, name, h("span", { class: "tab-count", text: String(n) }));
        }),
      );
    }

    panel(tab, tabbed) {
      const rows = tab.rows || [];
      const tba = this.tbaRows(tab);
      const bits = [
        `${rows.length} ${rows.length === 1 ? "model" : "models"}`,
        tba.length ? `${tba.length} TBA` : null,
        isNum(tab.episodes) && tab.episodes ? `${int(tab.episodes)} episodes` : null,
        isNum(tab.tasks) && tab.tasks ? `${int(tab.tasks)} ${tab.tasks === 1 ? "task" : "tasks"}` : null,
        this.doc.generated_at ? `built ${String(this.doc.generated_at).slice(0, 10)}` : null,
      ].filter(Boolean);
      return h("section", tabbed ? { id: "suite-panel", role: "tabpanel", "aria-labelledby": `tab-${tab.suite || this.suite}` } : { id: "suite-panel" },
        h("div", { class: "toolbar" },
          h("p", { class: "meta-line" }, h("span", { class: "suite-name", text: tab.suite || this.suite }), " ", bits.join(" · ")),
          rows.length ? this.controls() : null),
        rows.length || tba.length ? this.table(rows, tab, tba) : this.empty(),
        this.addModelForm(),
        this.sweeps(tab),
      );
    }

    /** The sweep commands the runs came from, as typed, under the table. */
    sweeps(tab) {
      const commands = Array.isArray(tab.commands) ? tab.commands : [];
      if (!commands.length) return null;
      return h("div", { class: "command sweeps" },
        h("p", { class: "label", text: commands.length === 1 ? "Sweep command" : "Sweep commands" }),
        commands.map((c) => [
          h("p", { class: "command-label", text: c.label }),
          this.commandBox(c.text),
        ]),
      );
    }

    /** A folded "Add model" form under the table: a name becomes a TBA row. */
    addModelForm() {
      const input = h("input", {
        type: "text", name: "model", placeholder: "Model or agent config name",
        "aria-label": "Model to add", autocomplete: "off", spellcheck: "false",
      });
      const form = h("form", {
        class: "add-model-form",
        onsubmit: (event) => {
          event.preventDefault();
          this.addModel(input.value);
        },
      }, input, h("button", { type: "submit", class: "copy", text: "Add" }));
      const box = h("details", { class: "add-model", open: this.adding },
        h("summary", { text: "+ Add model" }),
        form,
        h("p", { class: "muted small", text: "Listed as TBA until its runs are in. Kept in this browser only." }));
      box.addEventListener("toggle", () => { this.adding = box.open; });
      return box;
    }

    /** Success as % or 0-1, and which columns show. */
    controls() {
      const seg = (value, label, title) => h("button", {
        type: "button", class: "seg", "aria-pressed": this.float === value ? "true" : "false", title,
        "data-fmt": value ? "float" : "pct", onclick: () => this.update({ float: value }, `[data-fmt="${value ? "float" : "pct"}"]`),
      }, label);
      return h("div", { class: "controls" },
        h("span", { class: "control", role: "group", "aria-label": "Show success as" },
          h("span", { class: "control-label", "aria-hidden": "true", text: "Success" }),
          h("span", { class: "segmented" }, seg(false, "%", "success as a percentage"), seg(true, "0–1", "success as a fraction from 0 to 1"))),
        this.columnsMenu(),
      );
    }

    /** The Columns menu: a checklist of every column that can be hidden,
     *  each with its description, and a way back to the defaults. */
    columnsMenu() {
      const optional = COLUMNS.filter((c) => !c.locked);
      const shown = optional.filter((c) => this.cols.has(c.key)).length;
      const noTokens = this.doc && this.doc.tokens === false;
      const box = h("details", { class: "columns-menu", open: this.colsOpen },
        h("summary", { class: "toggle" }, "Columns", h("span", { class: "tab-count", text: `${shown}/${optional.length}` })),
        h("div", { class: "columns-pop", role: "group", "aria-label": "Columns to show" },
          optional.map((c) => h("label", { class: "col-option" },
            h("input", {
              type: "checkbox", "data-col": c.key, checked: this.cols.has(c.key),
              onchange: (event) => this.toggleColumn(c.key, event.target.checked),
            }),
            h("span", { class: "col-option-text" },
              h("span", { class: "col-option-name", text: c.label }),
              h("span", { class: "col-option-desc", text: c.key === "tokens" && noTokens ? "no run reported tokens" : c.description })))),
          h("button", {
            type: "button", class: "more", "data-col": "reset",
            onclick: () => this.update({ cols: new Set(DEFAULT_COLUMNS) }, '[data-col="reset"]'),
          }, "Reset to defaults")));
      box.addEventListener("toggle", () => { this.colsOpen = box.open; });
      box.addEventListener("keydown", (event) => {
        if (event.key !== "Escape" || !box.open) return;
        box.open = false;
        box.querySelector("summary").focus();
      });
      box.addEventListener("focusout", (event) => { if (box.open && !box.contains(event.relatedTarget)) box.open = false; });
      return box;
    }

    /** A success rate in the chosen format. */
    rate(value) {
      if (!isNum(value)) return DASH;
      return this.float ? value.toFixed(3) : pct(value);
    }

    empty() {
      return h("div", { class: "empty", role: "status" },
        h("p", { class: "empty-title", text: "No models yet." }),
        h("p", { class: "empty-body" },
          "Run a sweep, then see it here with ", h("code", { text: "uv run -m open_apps.results_preview" }), "."),
      );
    }

    table(rows, tab, tba = []) {
      const cols = this.columns();
      const sorted = sortRows(rows, this.sort.key, this.sort.dir);
      const col = COLUMNS.find((c) => c.key === this.sort.key) || COLUMNS[2];
      return h("div", { class: "table-wrap", tabindex: "0", role: "region", "aria-label": "Leaderboard table (scrolls sideways)" },
        h("table", { class: "board" },
          h("caption", { class: "sr-only", text:
            `${tab.suite || this.suite} leaderboard, sorted by ${col.label} ${this.sort.dir === "asc" ? "ascending" : "descending"}. ` +
            "Column headers are buttons that sort; model names open the model's page." }),
          h("thead", {}, h("tr", {}, cols.map((c) => this.th(c)))),
          h("tbody", {}, sorted.map((row) => this.tr(row, cols)), tba.map((e) => this.tbaTr(e, cols))),
        ),
      );
    }

    th(col) {
      const active = this.sort.key === col.key;
      // ⇅ rather than ↕, which has an emoji form some fonts fall back to.
      const arrow = active ? (this.sort.dir === "asc" ? "↑" : "↓") : "⇅";
      return h("th", {
        scope: "col", class: `col-${col.kind} col-${col.key}`,
        "aria-sort": active ? (this.sort.dir === "asc" ? "ascending" : "descending") : null,
      },
        h("button", {
          class: "sort", type: "button", "data-sort": col.key, "data-tip": col.description || null,
          onclick: () => this.setSort(col.key),
        },
          h("span", { class: "th-label", text: col.label }),
          h("span", { class: "arrow", "aria-hidden": "true", text: arrow }),
        ),
        col.description ? tipButton(col.label, col.description) : null,
      );
    }

    tr(row, cols) {
      const t = totalsOf(row) || {};
      return h("tr", { class: "row" }, cols.map((col) => {
        switch (col.kind) {
          case "rank": return h("td", { class: "col-rank" }, h("span", { class: "rank", text: isNum(row.rank) ? String(row.rank) : DASH }));
          case "agent": return this.agentCell(row);
          case "rate": return this.rateCell(row[col.key], col.key);
          case "mean": return this.numCell(row[col.key] && row[col.key].rate, mean, "not reported");
          case "total": return this.totalCell(t, col);
          default: return h("td", { text: DASH });
        }
      }));
    }

    /** A model with no finished runs yet: faded, unranked, not a link. */
    tbaTr(entry, cols) {
      const why = { sweep: "TBA · in a sweep, no finished runs yet", listed: "TBA", here: "TBA · added here" }[entry.source];
      return h("tr", { class: "row tba", "data-tba": entry.name }, cols.map((col) => {
        if (col.kind === "rank") return h("td", { class: "col-rank" }, h("span", { class: "rank", text: DASH }));
        if (col.kind !== "agent") return h("td", { class: `num na col-${col.key}` }, srOnly("not run yet"));
        return h("th", { scope: "row", class: "col-agent" },
          h("span", { class: "agent-name", text: entry.name }),
          entry.source === "here" ? h("button", {
            type: "button", class: "tba-remove", title: "Remove", "aria-label": `Remove ${entry.name}`,
            onclick: () => this.removeModel(entry.name),
          }, "×") : null,
          h("span", { class: "agent-sub", text: why }));
      }));
    }

    agentCell(row) {
      const coverage = isLocal(row) && isNum(row.covered) && isNum(row.n_cells)
        ? `${row.covered}/${row.n_cells} cells` : null;
      const errored = isNum(row.errored) && row.errored > 0 ? `${row.errored} errored` : null;
      const sub = [row.org, row.model && row.model !== row.agent ? row.model : null, coverage, errored].filter(Boolean).join(" · ");
      return h("th", { scope: "row", class: "col-agent" },
        h("a", {
          class: "model-link", href: `#${this.hashFor({ model: row.id, episode: null, showAll: false, by: BREAKDOWNS[0][0], examples: "mistakes" })}`,
          "data-model": row.id,
          onclick: (event) => {
            if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
            event.preventDefault();
            this.openModel(row.id);
          },
        }, h("span", { class: "agent-name", text: row.agent || row.id }), h("span", { class: "go", "aria-hidden": "true", text: "→" })),
        sub ? h("span", { class: "agent-sub", text: sub }) : null,
      );
    }

    rateCell(cell, key) {
      const rate = cell && cell.rate;
      if (!isNum(rate)) return h("td", { class: `num na col-${key}`, title: "not measured" }, h("span", { "aria-hidden": "true", text: DASH }), srOnly("not measured"));
      const lo = cell.ci_low, hi = cell.ci_high;
      const hasCI = isNum(lo) && isNum(hi);
      const ciText = hasCI ? `95% CI ${this.rate(lo)} to ${this.rate(hi)}, n=${cell.n}` : `n=${cell.n}`;
      return h("td", { class: `num col-${key}`, title: ciText },
        h("span", { class: "val", text: this.rate(rate) }),
        hasCI ? h("span", { class: "whisker", "aria-hidden": "true" },
          h("span", { class: "ci", style: `left:${clamp01(lo) * 100}%;width:${Math.max(0, clamp01(hi) - clamp01(lo)) * 100}%` }),
          h("span", { class: "dot", style: `left:${clamp01(rate) * 100}%` })) : null,
        srOnly(` (${ciText})`),
      );
    }

    totalCell(t, col) {
      const value = t[col.total];
      if (col.fmt === "mean") return this.numCell(value, mean, "not reported");
      if (col.fmt !== "compact") return this.numCell(value, int, "not reported");
      const partial = isNum(t.tokens_reported) && isNum(t.episodes) && t.tokens_reported < t.episodes
        ? ` over the ${t.tokens_reported} of ${t.episodes} episodes that reported tokens` : "";
      return this.numCell(value, compact, "not reported", isNum(value) ? `${int(value)}${partial}` : null);
    }

    numCell(value, fmt, why, title) {
      if (!isNum(value)) return h("td", { class: "num na", title: why }, h("span", { "aria-hidden": "true", text: DASH }), srOnly(why));
      return h("td", { class: "num", title: title || null }, h("span", { class: "val", text: fmt(value) }));
    }

    // -- the model page -----------------------------------------------------------

    modelPage(row, tab) {
      const d = row.details || {};
      const t = d.totals || {};
      const episodes = d.episodes || [];
      this.episodesNow = episodes;
      const where = [
        isNum(t.episodes) ? `${int(t.episodes)} episodes` : null,
        isNum(t.tasks) ? `${int(t.tasks)} ${t.tasks === 1 ? "task" : "tasks"}` : null,
        isNum(t.apps) ? `${t.apps} ${t.apps === 1 ? "app" : "apps"}` : null,
      ].filter(Boolean).join(" · ");
      const context = [
        tab.suite || this.suite,
        isNum(row.covered) && isNum(row.n_cells) ? `${row.covered}/${row.n_cells} cells` : null,
        isNum(t.errored) && t.errored > 0 ? `${t.errored} errored (not scored)` : null,
        row.date ? `${isLocal(row) ? "last run" : "packed"} ${row.date}` : null,
      ].filter(Boolean).join(" · ");
      return h("section", { class: "model", "aria-labelledby": "model-name" },
        h("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
          h("a", {
            href: `#${this.hashFor({ model: null, episode: null, showAll: false })}`,
            onclick: (event) => {
              if (event.metaKey || event.ctrlKey || event.shiftKey || event.button !== 0) return;
              event.preventDefault();
              this.closeModel();
            },
          }, "Leaderboard"),
          h("span", { class: "sep", "aria-hidden": "true", text: "/" }),
          h("span", { "aria-current": "page", text: row.agent || row.id })),
        h("div", { class: "model-head" },
          h("div", {},
            row.org || row.model ? h("p", { class: "model-org", text: [row.org, row.model && row.model !== row.agent ? row.model : null].filter(Boolean).join(" · ") }) : null,
            h("h3", { class: "model-name", id: "model-name", tabindex: "-1" },
              h("span", { text: row.agent || row.id }),
              isNum(row.rank) ? h("span", { class: "rank-badge", text: `Rank #${row.rank}` }) : null),
            context ? h("p", { class: "model-context", text: context }) : null),
          where ? h("p", { class: "model-where", text: where }) : null),
        this.tiles(row, t),
        this.config(row, d),
        this.breakdowns(d),
        this.examplesPanel(row, episodes),
      );
    }

    tiles(row, t) {
      const s = row.success || {};
      const ci = isNum(s.ci_low) && isNum(s.ci_high) ? ` · 95% CI ${this.rate(s.ci_low)}–${this.rate(s.ci_high)}` : "";
      const tile = (label, value, sub, cls) => h("div", { class: `tile ${cls || ""}` },
        h("p", { class: "tile-label", text: label }),
        h("p", { class: "tile-value" }, value),
        sub ? h("p", { class: "tile-sub", text: sub }) : null);
      const partial = isNum(t.tokens_reported) && t.tokens_reported < t.episodes ? ` · ${t.tokens_reported} of ${t.episodes} episodes reported` : "";
      return h("div", { class: "tiles" },
        tile("Success", this.rate(s.rate), isNum(t.successes) ? `${int(t.successes)} passed / ${int(t.scored)} episodes${ci}` : null, "good"),
        tile("Mistakes", t.mistakes ? h("button", {
          type: "button", class: "jump", "aria-label": `${int(t.mistakes)} mistakes: show them in Examples`,
          onclick: () => this.jumpToMistakes(() => true),
        }, int(t.mistakes)) : int(t.mistakes), isNum(t.mistakes) && t.scored ? `${pct(t.mistakes / t.scored)} of scored episodes failed their check` : null, t.mistakes ? "bad" : "bad zero"),
        tile("Steps", int(t.steps), isNum(t.steps_mean) ? `avg ${mean(t.steps_mean_success)} passed · ${mean(t.steps_mean_failure)} failed · median ${mean(t.steps_median)}` : null),
        tile("Tokens", compact(t.tokens_mean),
          isNum(t.tokens_mean) ? `mean in + out per episode · ${int(t.tokens)} total${partial}` : "not reported by the agent"),
      );
    }

    config(row, d) {
      const sections = d.config || [];
      const facts = [
        isNum(d.config_variants) && d.config_variants > 1 ? `${d.config_variants} agent configs across these runs; the latest is shown` : null,
        d.git_commit ? `commit ${String(d.git_commit).slice(0, 12)}` : null,
      ].filter(Boolean).join(" · ");
      return h("section", { class: "panel config", "aria-labelledby": "config-title" },
        h("div", { class: "panel-head" },
          h("h4", { class: "panel-title", id: "config-title", text: "Launch config" }),
          h("p", { class: "panel-note", text: facts || (!sections.length ? null : "from the runs' config.yaml") })),
        sections.length
          ? h("div", { class: "config-grid" }, sections.map((sec) => this.configSection(sec)))
          : h("p", { class: "muted pad", text: "No config was found next to these runs." }),
        this.reproduce(d),
        isLocal(row) ? this.logs(row) : null,
      );
    }

    /** The launcher commands that run the row's runs again: one per
     *  configuration (and per tasks × variations grid), with what explains them.
     *  Folded until opened: the commands are long and only wanted when re-running. */
    reproduce(d) {
      const commands = Array.isArray(d.commands) ? d.commands : d.command ? [{ text: d.command }] : [];
      if (!commands.length) return null;
      return h("details", { class: "command reproduce" },
        h("summary", { class: "label" }, "Reproduce",
          h("span", { class: "count", text: `${commands.length} ${commands.length === 1 ? "command" : "commands"}` })),
        (d.command_notes || []).map((n) => h("p", { class: "muted small command-note", text: n })),
        commands.map((c) => [
          commands.length > 1 && c.label ? h("p", { class: "command-label", text: c.label }) : null,
          this.commandBox(c.text),
        ]),
      );
    }

    /** A local-preview row: the logs dirs it was read from. */
    logs(row) {
      const notes = [
        "Scored from each run's summary_info.json.",
        isNum(row.duplicates_dropped) && row.duplicates_dropped > 0
          ? `${row.duplicates_dropped} re-runs were replaced (an errored run loses to its re-run, otherwise the later run wins).` : null,
        isNum(row.errored) && row.errored > 0
          ? `${row.errored} runs hit an infrastructure error and are left out of the rate.` : null,
      ].filter(Boolean).join(" ");
      return h("div", { class: "logs" },
        h("p", { class: "label", text: "Logs" }),
        h("ul", {}, row.logs.map((p) => h("li", {}, h("code", { text: String(p) })))),
        h("p", { class: "muted small", text: notes }),
      );
    }

    command(label, text) {
      return h("div", { class: "command" }, h("p", { class: "label", text: label }), this.commandBox(text));
    }

    commandBox(text) {
      const copy = h("button", { type: "button", class: "copy", text: "Copy" });
      copy.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(text);
          copy.textContent = "Copied";
        } catch (e) {
          copy.textContent = "Select and copy";
        }
        setTimeout(() => { copy.textContent = "Copy"; }, 1600);
      });
      return h("div", { class: "command-box" }, h("code", { text }), copy);
    }

    configSection(sec) {
      return h("div", { class: "config-sec" },
        h("p", { class: "label", text: sec.name }),
        h("table", { class: "kv" },
          h("caption", { class: "sr-only", text: `${sec.name} config` }),
          h("tbody", {}, (sec.items || []).map(([k, v]) => {
            const text = v === null || v === undefined ? "null" : typeof v === "object" ? JSON.stringify(v) : String(v);
            return h("tr", {},
              h("th", { scope: "row", text: k }),
              h("td", {}, text.length > 120
                ? h("details", {}, h("summary", { text: `${text.slice(0, 80)}…` }), h("pre", { text }))
                : h("code", { text })));
          })),
        ),
      );
    }

    breakdowns(d) {
      const data = d.breakdowns || {};
      const names = BREAKDOWNS.map(([k]) => k);
      const onKey = (event) => {
        const i = names.indexOf(this.by);
        const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: names.length - 1 }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        const by = names[(next + names.length) % names.length];
        this.update({ by }, `[data-by="${by}"]`);
      };
      const [, label, key] = BREAKDOWNS.find(([k]) => k === this.by) || BREAKDOWNS[0];
      const rows = data[key] || [];
      const maxMistakes = Math.max(1, ...rows.map((r) => r.mistakes || 0));
      return h("section", { class: "panel breakdown", "aria-labelledby": "breakdown-title" },
        h("div", { class: "panel-head" },
          h("h4", { class: "panel-title", id: "breakdown-title", text: "Breakdown" }),
          h("div", { class: "subtabs", role: "tablist", "aria-label": "Break down by", onkeydown: onKey },
            BREAKDOWNS.map(([k, l]) => h("button", {
              type: "button", class: "subtab", role: "tab", "data-by": k, "aria-selected": k === this.by ? "true" : "false",
              "aria-controls": "breakdown-table", tabindex: k === this.by ? "0" : "-1", onclick: () => this.update({ by: k }, `[data-by="${k}"]`),
            }, l)))),
        rows.length ? h("div", { class: "table-wrap", id: "breakdown-table", role: "tabpanel", tabindex: "0", "aria-label": `${label} breakdown` },
          h("table", { class: "board breakdown-table" },
            h("thead", {}, h("tr", {}, [
              [this.by === "app" ? "App / layout" : label, this.by === "app" ? "the app an episode's task is in, then each of its layouts" : null],
              ["Episodes", "episodes scored in this slice", "num"],
              ["Tasks", "distinct tasks among them", "num"],
              ["Success", "share of this slice's scored episodes that passed their check", "num"],
              ["Mistakes", "scored episodes that failed their check. Click a count to see them in Examples", "num"],
              ["Steps ✓", "mean steps of the episodes that passed", "num"],
              ["Steps ✗", "mean steps of the episodes that failed", "num"],
            ].map(headCell))),
            h("tbody", {}, this.by === "app"
              ? rows.flatMap((app) => [
                this.breakdownRow(appLabel(app.value), app, maxMistakes, "group", (e) => e.app === app.value),
                ...(data.layout || []).filter((l) => l.app === app.value)
                  .map((l) => this.breakdownRow(l.value, l, maxMistakes, "sub", (e) => e.app === l.app && e.layout === l.value)),
              ])
              : rows.map((r) => this.breakdownRow(key === "device" ? deviceLabel(r) : String(r.value), r, maxMistakes, null,
                key === "device" ? (e) => e.device === r.value : (e) => e.theme === r.value)))))
          : h("p", { class: "muted pad", text: "No episodes to break down." }),
      );
    }

    breakdownRow(name, r, maxMistakes, kind, inSlice) {
      const rate = r.success_rate;
      return h("tr", { class: kind ? `b-${kind}` : null },
        h("th", { scope: "row" }, kind === "sub" ? h("span", { class: "indent", "aria-hidden": "true", text: "↳ " }) : null, name),
        h("td", { class: "num", text: int(r.episodes) }),
        h("td", { class: "num", text: int(r.tasks) }),
        h("td", { class: "num bar-cell" },
          h("span", { class: "val", text: this.rate(rate) }),
          isNum(rate) ? h("span", { class: "meter good", "aria-hidden": "true" }, h("span", { style: `width:${clamp01(rate) * 100}%` })) : null),
        h("td", { class: "num bar-cell" },
          r.mistakes ? h("button", {
            type: "button", class: "val jump", "aria-label": `${int(r.mistakes)} mistakes in ${name}: show them in Examples`,
            onclick: () => this.jumpToMistakes(inSlice),
          }, int(r.mistakes)) : h("span", { class: "val", text: int(r.mistakes) }),
          h("span", { class: "meter bad", "aria-hidden": "true" }, h("span", { style: `width:${clamp01((r.mistakes || 0) / maxMistakes) * 100}%` }))),
        h("td", { class: "num", text: mean(r.steps_mean_success) }),
        h("td", { class: "num", text: mean(r.steps_mean_failure) }),
      );
    }

    // -- examples -------------------------------------------------------------------

    examplesPanel(row, episodes) {
      const lists = {
        mistakes: episodes.filter((e) => e.success === false),
        successes: episodes.filter((e) => e.success === true),
        errored: episodes.filter((e) => e.termination === "error"),
        actions: episodes.filter((e) => Array.isArray(e.trace) && e.trace.length),
      };
      const kinds = [["mistakes", "Mistakes"], ["successes", "Successes"], ["errored", "Errored"], ["actions", "Action logs"]]
        .filter(([k]) => (k !== "errored" && k !== "actions") || lists[k].length)
        .map(([k, l]) => [k, l, lists[k].length]);
      const list = lists[this.examples] || lists.mistakes;
      const selected = list.find((e) => e.id === this.episode) || list[0] || null;
      const onKey = (event) => {
        const names = kinds.map(([k]) => k);
        const i = names.indexOf(this.examples);
        const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: names.length - 1 }[event.key];
        if (next === undefined) return;
        event.preventDefault();
        const ex = names[(next + names.length) % names.length];
        this.slice = null;
        this.update({ examples: ex, episode: null, showAll: false }, `[data-ex="${ex}"]`);
      };
      return h("section", { class: "panel examples", "aria-labelledby": "examples-title" },
        h("div", { class: "panel-head" },
          h("h4", { class: "panel-title", id: "examples-title", text: "Examples" }),
          h("div", { class: "subtabs", role: "tablist", "aria-label": "Episodes", onkeydown: onKey },
            kinds.map(([k, l, n]) => h("button", {
              type: "button", class: "subtab", role: "tab", "data-ex": k, "aria-selected": k === this.examples ? "true" : "false",
              "aria-controls": "examples-body", tabindex: k === this.examples ? "0" : "-1",
              onclick: () => { this.slice = null; this.update({ examples: k, episode: null, showAll: false }, `[data-ex="${k}"]`); },
            }, l, h("span", { class: "tab-count", text: String(n) }))))),
        h("div", { class: "examples-body", id: "examples-body", role: "tabpanel" },
          list.length ? [
            h("div", { class: "episode-list" },
              h("table", { class: "board episodes" },
                h("caption", { class: "sr-only", text: `${this.examples}: choose an episode to see its outcome and action log` }),
                h("thead", {}, h("tr", {}, [
                  ["Task", "the task, then the app variation it ran in (anything not default)"],
                  ["Ended", "why the episode stopped"],
                  ["Steps", "actions the agent took", "num"],
                ].map(headCell))),
                h("tbody", {}, list.map((e) => this.episodeRow(e, selected))))),
            selected ? this.episodeDetail(row, selected) : null,
          ] : h("p", { class: "muted pad", text: this.examples === "successes" ? "No successes yet." : this.examples === "errored" ? "No errored runs." : this.examples === "actions" ? "No action logs: none of the sampled runs kept a log." : "No mistakes: every scored episode passed its check." }),
        ),
      );
    }

    episodeRow(e, selected) {
      const active = selected && e.id === selected.id;
      const cell = [appLabel(e.app), e.layout !== "default" ? e.layout : null, e.theme !== "default" ? e.theme : null,
        e.content && e.content !== "default" ? e.content : null, e.device !== "desktop" ? e.device : null].filter(Boolean).join(" · ");
      const inSlice = this.slice && e.success === false && this.slice(e);
      return h("tr", { class: ["ep", active ? "active" : null, inSlice ? "in-slice" : null].filter(Boolean).join(" ") },
        h("th", { scope: "row" },
          h("button", {
            type: "button", class: "ep-pick", "data-ep": String(e.id), "aria-pressed": active ? "true" : "false",
            onclick: () => this.update({ episode: e.id }, `[data-ep="${e.id}"]`),
          }, h("span", { class: "ep-task", text: e.task || `episode ${e.id}` }), h("span", { class: "ep-cell", text: cell }))),
        h("td", {}, h("span", { class: `tag ${e.success ? "good" : e.success === null ? "warn" : "bad"}`, text: ENDINGS[e.termination] || String(e.termination || DASH) })),
        h("td", { class: "num", text: int(e.steps) }),
      );
    }

    /** Open the Mistakes list at the first mistake in a breakdown slice,
     *  mark the slice's rows, and scroll it into view. */
    jumpToMistakes(inSlice) {
      const first = (this.episodesNow || []).find((e) => e.success === false && inSlice(e));
      if (!first) return;
      this.slice = inSlice;
      this.update({ examples: "mistakes", episode: first.id, showAll: false });
      const smooth = matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
      requestAnimationFrame(() => {
        const sr = this.shadowRoot;
        // The list first, at once: two smooth scrolls at the same time cancel
        // each other, and only the page's needs to be seen moving.
        const pick = sr.querySelector(`[data-ep="${first.id}"]`);
        const list = pick && pick.closest(".episode-list");
        if (list) {
          const head = list.querySelector("thead");
          list.scrollTop = pick.closest("tr").offsetTop - (head ? head.offsetHeight : 0) - 6;
          pick.focus({ preventScroll: true });
        }
        const panel = sr.querySelector(".panel.examples");
        if (panel) panel.scrollIntoView({ behavior: smooth, block: "start" });
      });
    }

    mediaURL(row, e, name) {
      const attr = this.getAttribute("media-base");
      if (!attr || /^[a-z][a-z0-9+.-]*:/i.test(attr)) return null;
      const base = new URL(attr, document.baseURI);
      if (base.origin !== location.origin) return null;
      return new URL(`${encodeURIComponent(row.id)}/${e.id}/${name}`, base.href.endsWith("/") ? base.href : base.href + "/").href;
    }

    episodeDetail(row, e) {
      const meta = [appLabel(e.app), `layout ${e.layout}`, `theme ${e.theme}`,
        e.content && e.content !== "default" ? `content ${e.content}` : null, e.device, `${int(e.steps)} steps`,
        isNum(e.tokens) ? `${compact(e.tokens)} tokens` : null,
        isNum(e.wall_s) ? `${Math.round(e.wall_s)}s` : null].filter(Boolean).join(" · ");
      const verdict = {
        success: "Passed the task's check (cum_reward ≥ 1).",
        max_steps: "Ran out of steps without passing the task's check.",
        stopped: "Ended the episode itself without passing the task's check.",
        error: "Hit an infrastructure error: not scored.",
      }[e.termination];
      const outcome = [
        verdict ? h("p", { text: verdict }) : null,
        e.message ? h("p", {}, h("span", { class: "k", text: "Agent said " }), h("q", { text: e.message })) : null,
        e.error ? h("p", { class: "err" }, h("span", { class: "k", text: "Error " }), e.error) : null,
        e.final_action ? h("p", {}, h("span", { class: "k", text: "Last action " }), h("code", { text: e.final_action })) : null,
        Array.isArray(e.changes)
          ? (e.changes.length
            ? h("div", {}, h("p", { class: "k", text: "Changed" }), h("ul", { class: "changes" }, e.changes.map((c) => h("li", { text: c }))))
            : h("p", {}, h("span", { class: "k", text: "Changed " }), "nothing in any app"))
          : null,
      ];
      const kind = e.success ? "Success" : e.success === null ? "Errored" : "Mistake";
      return h("article", { class: `episode ${e.success ? "is-good" : "is-bad"}`, "aria-labelledby": "episode-title" },
        h("div", { class: "episode-head" },
          h("p", { class: "eyebrow-sm", text: `${kind} · episode ${e.id}` }),
          h("span", { class: `tag ${e.success ? "good" : e.success === null ? "warn" : "bad"}`, text: ENDINGS[e.termination] || String(e.termination || DASH) })),
        h("h5", { class: "episode-title", id: "episode-title", text: e.task || `episode ${e.id}` }),
        h("p", { class: "episode-meta", text: meta }),
        h("div", { class: "quote expected" }, h("p", { class: "label", text: "Goal" }), h("p", { text: e.goal || DASH })),
        h("div", { class: `quote ${e.success ? "expected" : "actual"}` }, h("p", { class: "label", text: "Outcome" }), outcome),
        e.variation && e.variation !== "default" ? h("div", { class: "quote" }, h("p", { class: "label", text: "App variation" }), h("code", { text: e.variation })) : null,
        this.media(row, e),
        this.trace(row, e),
        e.command ? this.command("Rerun this episode", e.command) : null,
        e.dir ? h("div", { class: "logs" }, h("p", { class: "label", text: "Run directory" }), h("code", { text: e.dir })) : null,
      );
    }

    media(row, e) {
      const m = e.media || {};
      const shots = Array.isArray(m.screenshots) ? m.screenshots : [];
      if (!shots.length && !m.video) return null;
      const video = m.video && this.mediaURL(row, e, "video.webm");
      const canShow = shots.length ? this.mediaURL(row, e, `screenshot/${shots[0]}.png`) : video;
      if (!canShow) {
        const what = [shots.length ? `${shots.length} screenshots` : null, m.video ? "a recording" : null].filter(Boolean).join(" and ");
        return h("p", { class: "muted small media-note" }, `This episode has ${what} next to its logs; the served preview (`,
          h("code", { text: "uv run -m open_apps.results_preview" }), ") shows them.");
      }
      return h("div", { class: "media" },
        video ? h("video", { class: "recording", src: video, controls: true, preload: "metadata", "aria-label": "Episode recording" }) : null,
        shots.length ? h("div", { class: "shots", role: "list", "aria-label": "Screenshots by step" },
          shots.map((step) => {
            const url = this.mediaURL(row, e, `screenshot/${step}.png`);
            return h("a", { role: "listitem", class: "shot", href: url, target: "_blank", rel: "noopener", title: `step ${step}` },
              h("img", { src: url, alt: `Screenshot at step ${step}`, loading: "lazy" }),
              h("span", { class: "shot-step", text: String(step) }));
          })) : null,
      );
    }

    /** The action log of a sampled run, as a table: what the agent did at
     *  each step, why, and any error the action hit. */
    trace(row, e) {
      const steps = e.trace || [];
      if (!steps.length) return null;
      const errors = steps.some((s) => s.error);
      return h("details", { class: "trace", open: true },
        h("summary", {}, `Action log · ${steps.length} ${steps.length === 1 ? "step" : "steps"}`),
        h("div", { class: "actions-wrap", tabindex: "0", role: "region", "aria-label": "Action log (scrolls)" },
          h("table", { class: "board actions" },
            h("thead", {}, h("tr", {}, [
              ["Step", "the step number, from 0", "num"],
              ["Action", "the action the agent sent to the browser"],
              ["Reasoning", "what the agent said before acting (long reasoning is cut)"],
              errors ? ["Error", "the error the action hit, if any"] : null,
            ].filter(Boolean).map(headCell))),
            h("tbody", {}, steps.map((s) => h("tr", { class: s.error ? "has-error" : null },
              h("td", { class: "num step-n", text: String(s.step) }),
              h("td", {}, h("code", { class: "step-action", text: s.action || DASH })),
              h("td", { class: "step-think", text: s.think || DASH }),
              errors ? h("td", { class: "step-error", text: s.error || "" }) : null))))),
      );
    }

    footnote() {
      const boot = this.doc && this.doc.bootstrap;
      const method = boot && typeof boot.ci_method === "string" ? boot.ci_method : null;
      return h("div", { class: "footnote" },
        h("p", {},
          "Success is the share of scored episodes whose task check passed (BrowserGym's cum_reward ≥ 1, from each run's summary_info.json, or its episode.json when it has no summary_info.json and config.yaml pair), ",
          "with a 95% Wilson interval. A mistake is a scored episode that failed its check; \"ended\" is why it stopped. ",
          "Errored runs hit an infrastructure error (the web app or model server failed), not an agent failure, and are left out of the rate. ",
          "Steps are per episode, totals are summed across every run, and re-runs of a cell count once: an errored run loses to its re-run, otherwise the later run wins. ",
          "This is a local preview of your own runs, not a benchmark result: models are ranked side by side whatever they ran, so compare Episodes and Tasks too. An episode is one run of a task in one app variation with one seed, so a task run under 11 variations is 11 episodes."),
        method ? h("details", { class: "ci-method" },
          h("summary", { text: "How the intervals are computed" }),
          h("p", { text: method })) : null,
      );
    }
  }

  window.OpenAppsLeaderboard = { sortRows, COLUMNS };
  if (!customElements.get("openapps-leaderboard")) {
    customElements.define("openapps-leaderboard", OpenAppsLeaderboardElement);
  }
})();
