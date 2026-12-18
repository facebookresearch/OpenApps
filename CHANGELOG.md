# Changelog

All notable changes to OpenApps are recorded here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow
[Semantic Versioning](https://semver.org/spec/v2.0.0.html): a major version
changes what an agent observes or how it is scored, so results are comparable
only within one major version.

Every release is a git tag. To reproduce a result, check out its tag and run
`uv sync` there; the tag pins the code, the configs and `uv.lock` together.

## [Unreleased]

**Files.** A Files app shared by every other app: the bank writes statements
into it, the shop writes receipts, and its Code folder is the code editor's
workspace. Documents are real PDFs, read in the browser with pdf.js. Purchase
targets now expect a receipt, so purchase scores are not comparable with
2.0.0.

**Contacts.** Names now live in one place. The messenger stores phone numbers
and emails, never names, and asks Contacts what to draw, so saving an unknown
number renames its thread everywhere. Messenger state changes shape, and
Contacts is pinned to every task's desktop, so scores are not comparable with
2.0.0.

### Added

- **Files** (`/files`): folders, list and grid views, search, sort, upload,
  rename, move, duplicate and delete, and a Recently Deleted bin that keeps
  items for 30 days (counted from the pinned date, never purged on its own).
  A PDF viewer with page thumbnails, zoom and a text layer, plus image and
  highlighted text viewers. Layouts `default` and `icons`; a single pane on
  phones. Seeded with medical reports, lab results, a lease, an insurance
  card, a W-2, a bank statement and a parking permit, kept as committed files.
  Scored at `/files_all`. Always served: other apps write into it, so a config
  without it is refused at launch.
- **PDF documents**: a small deterministic PDF writer (`open_apps.pdf_writer`)
  and vendored pdf.js 6.4.299 (legacy build, Apache-2.0). No new Python
  dependency and no build step.
- **Bank statements**: a Statements page per account; View opens the PDF in
  the Files reader and Download saves it to Files.
- **Shop receipts**: every order, seeded or checked out, has a PDF receipt in
  Files, linked from Orders and opened in the Files reader.
- **Reveal in Files** in the code editor.
- **File tasks** (`tasks=files`): delete, restore, permanently delete, rename
  and move a file, download a statement, file it away, and answer a question
  from a receipt (`AnswerTask`, scored from the agent's reply). Kept out of
  `all_tasks`, like the OpenBanking set.
- **Contacts** (`/contacts`): people with any number of phones and emails, a
  note and a favourite flag. List, card, edit and new forms, delete with a
  confirm step, search, and Copy pills on every number. Layouts `default`
  (list beside card), `list_detail` (one pane at a time) and `avatar_grid`
  (a grid of avatar tiles, the card opening over it); content packs for every language and description variation, the misleading ones with
  decoys such as a second "Bob". Scored at `/contacts_all`.
- **Unknown senders**: a thread from a number not in Contacts shows the
  formatted number and a "Not in your contacts" banner whose Add link opens a
  prefilled contact form. The default seed has one, from +1 (555) 014-2290.
- **Contact tasks** (`tasks=contacts`): add, edit and delete a contact, save
  the unknown sender, reply to them by number, and save-then-message them by
  name, each with casual, formal and unrelated-context phrasings. Kept out of
  `all_tasks`, like the OpenBanking set.
- Known sender names in the messenger link to their contact card.
- **Send money** in OpenBanking: a Send money link on every deposit account
  opens a form (from, to, amount, memo), a review, and a confirm. The payee is
  an email address or a phone number; the To field searches Contacts, a
  contact's name pays their handle, and paying someone new can save them to
  Contacts on the review step. The amount is read in either separator style
  ("18,50" is $18.50, "1.850,00" is $1,850.00) and the field reformats to
  what will be sent. A payment posts at once, dated on the pinned
  `as_of_date`, and lowers the account's balances, as a "Payment to {name}"
  row (translated in the German and Mandarin packs). Ledger rows gain
  `counterparty` and `memo` (null except on payments).
- **EVERYDAY CHECKING (...4417)**, Dana Reyes's own account, appended after
  the three business accounts in every content pack. Their ids and figures
  are unchanged.
- **Payment tasks** (`tasks=payments`): pay September's rent from the lease in
  Files (with a decoy landlord in the misleading Contacts pack), send Bob $18
  by name, and pay someone new and save them, each with three phrasings.
  `SendMoneyTask` scores the payee exactly and accepts any of a named
  contact's handles. Kept out of `all_tasks`.
- **OpenPasswords** (`/passwords`): a password manager in the style of
  1Password or Dashlane. Logins, Wi-Fi networks and secure notes in one
  vault, with a category sidebar, search, favourites, masked passwords with
  Reveal, Copy pills, new/edit forms, and a Recently Deleted bin emptied only
  by deleting permanently. Layouts `default` (sidebar, list and item) and
  `list_detail` (one pane at a time); content packs for every language and
  description variation, the misleading one with decoys such as a second
  "Mail". In the all-apps launcher but not docked by default, and pinnable.
  Scored at `/passwords_all`, which the agent's `goto` refuses.
- **Password tasks** (`tasks=passwords`): add, edit and delete items
  (`AddPasswordTask`, `EditPasswordTask`, `DeletePasswordTask`), each with
  casual, formal and unrelated-context phrasings. Kept out of `all_tasks`,
  like the OpenBanking set.
- `pinned_by_default: false` on a start-page inventory entry keeps that app
  out of `desktop.pinned: all`.
- **Results preview** (`uv run -m open_apps.results_preview <logs>`): a
  leaderboard of every model's runs, one row per model ranked by task success
  with a 95% interval, drilling down to each model's runs per task and
  variation and the command that reproduces them. A local sweep opens it when
  it finishes (`open_leaderboard=false` turns that off); `--out` writes one
  self-contained HTML file to share. Shared pages leave out API keys, model
  servers, paths and cluster settings. See `docs/results-preview.md`.
- Sweeps: `serve=vllm` starts the agent's model server beside a local sweep
  and stops it after; `agent.hostname=auto` also tries ports 8000-8009 (so
  several servers can share a node) and skips hosted-API agents in a mixed
  `agents=` sweep; `themes=a,b` makes one app variation per theme; and
  `variations=each_axis` / `each_axis_phone` name the baseline plus every other
  theme, language and set of alternate layouts, one change at a time.
- `tasks=default_tasks`: twelve distinct goals for each of eleven apps (132),
  each checked winnable, and not already won by doing nothing, under every
  language the `each_axis` variations select. With `variations=each_axis`
  that is 1,188 runs per agent.
- `agent.reasoning_effort`: sent as the request's `reasoning_effort`. OpenAI
  and Azure read it directly; vLLM passes it to the model's chat template.
  Unset, the request leaves it out.

### Changed

- `AppStateComparison` compares the files slice exactly (no fuzzy matching on
  file names).
- `AppStateComparison` pairs payments before diffing, by exact payee, and
  ignores a payment's date, description, type, memo and running balance, so a
  payment scores the same under every language pack. Null
  `counterparty`/`memo` keys are dropped, so targets that predate them match.
- Contacts' New Contact form and the bank's Save to Contacts share one insert
  path (`contacts_app.add_contact`).
- **Nothing in OpenBanking is pending.** A card charge from a shop checkout
  (and its overlimit notice, or a declined authorization) posts at once, dated
  on the pinned `as_of_date` with the card's running balance, like a payment.
  The seeded real-time transfer on BUS COMPLETE CHK is dated Aug 26, 2026 with
  its balance (no account figure changes), so it now appears on August's
  statement. Purchase targets predict the row's date (`posting_date`, which
  german/mandarin runs override) and balance; a seeded row without a date or
  balance is refused at launch. `note_pending_transfer_in_calendar_and_todo`
  becomes `note_realtime_transfer_in_calendar_and_todo`, with the same answer.
- `AppStateComparison` compares password-manager usernames, passwords and
  secure-note text exactly, so a near-miss secret cannot pass on string
  similarity.
- `/environment_variables` leaves the seeded password vault out of the config
  it serves; an agent can open that page.
- Parallel sweeps launch OpenPasswords (`config_parallel_tasks*.yaml`).
- Purchase targets expect one new receipt in Files; a declined card expects
  none.
- Parallel sweeps launch Files (`config_parallel_tasks*.yaml`).
- A new order is `Shipping` (was `Processing`) and stays so for the episode,
  dated on the run's pinned calendar like its receipt and card charge. Purchase
  targets expect `Shipping`.
- **The agent's `goto` refuses the state endpoints.** `/<app>_all` and
  `/maps/landmarks` serve the raw state rewards are scored from, so an agent
  could read the answer instead of using the apps. `goto` now resolves the
  url the way the browser will (so `/todo_all/.`, `/todo_all/%2e` and
  `/x/../todo_all` are caught), allows only http(s) (so a `data:` page cannot
  iframe an endpoint), and raises an error the agent sees as the action's
  error. Relative urls such as `goto('/calendar')` now work.
- **Messenger threads are keyed by handle.** `/messages_all` is now
  `[{"handle", "messages": [[text, sender, timestamp], ...]}]`, where
  `sender` is `"you"` or a handle; it held `user` names before. Thread URLs
  are `/messages/<handle>/`; the old name URLs redirect when exactly one
  contact matches.
- **`SendMessageTask.to` resolves through Contacts**: a handle or group key
  first, then an exact display name, then a unique first name. A name that
  matches several contacts, or none, raises a `ValueError` naming the
  candidates instead of scoring against a guessed thread.
- Messenger content packs moved to the handle-keyed `threads:` / `groups:`
  format. A pack still using the old name-keyed `chat_history` is refused at
  launch, with the new shape in the error.
- **Git history rewritten without `tests/generated_screenshots/`**, the
  `save_screenshots.py` output untracked in #144. Every commit SHA changed;
  file contents are otherwise identical, short SHAs quoted in commit messages
  were updated to match, and `v1.0-paper` points at its rewritten commit. A
  fresh clone is about 40 MB instead of about 190 MB. A clone made before the
  rewrite cannot pull: clone again, and carry over unpushed work with
  `git cherry-pick` or `git format-patch` / `git am`.
- **Reference screenshots are a canonical set.** `tests/reference_screenshots/`
  holds every route at `default`, eight representative routes each at
  `theme_dark` and `german`, and todo at `layout_kanban_board` (45 images;
  it was 5, and 3 had names the harness no longer produces, so only todo and
  maps were ever compared). `tests/test_reference_screenshots.py` keeps
  `default` covering every route, with each image named after a real route
  and variation and at the capture size. UI questions read
  `tests/reference_screenshots/default/`. `TESTING.md` says how to refresh a
  baseline.
- `tests/generated_screenshots/` is no longer tracked: it is
  `save_screenshots.py` output (403 PNGs, 58.7 MB) and is now gitignored.
- The shop UI question templates are stale: they describe the search-results
  page from before the shop rewrite, and the `fashion` / `home_kitchen`
  routes no longer exist. They are flagged in `templates.py` until rewritten.

### Fixed

- `uv run launch.py device=phone` opens a window exactly the phone's width.
  Chromium won't make a tabbed window narrower than about 500px, so the
  390px phone sat beside a ~110px blank strip; phone and tablet previews
  now open as a popup window, which has no such floor.
- Parallel sweeps launch every app: `config_parallel_tasks*.yaml` now include
  Contacts, and the goal-variation sweep includes `apps/theme` like
  `config.yaml` does, so its runs may differ from earlier ones.
- The todo "Add button" UI question's answer is the new-todo input row.
- A sweep job whose web app port is taken before the server binds it retries
  on a fresh port (up to 3 attempts, `+app_start_attempts=N`) instead of
  failing. Two jobs on one node could pick the same free port, and the second
  died with "address already in use" before its episode started.
- `mode=slurm_cluster` sweeps submit again. setuptools 82 removed
  `pkg_resources`, which submitit 1.5.3 imported when submitting, so every
  cluster sweep stopped with `ModuleNotFoundError` before submitting a job.
  submitit is now 1.5.4.
- `save_screenshots.py` exits 1 only on a mismatch. A capture with no
  reference is listed as saved but not compared, instead of failing every
  run on 23 missing references.
- Each step's token usage is recorded again: the agent opens AgentLab's
  tracker around its model calls, so `summary_info.json` has
  `stats.cum_input_tokens` and `stats.cum_output_tokens`.
- App header logos follow the theme's icon set, as the dock does: greyscale
  under `mono`.
- `material` theme: accent teal 700 and muted grey 700, so link and label text
  clears 4.5:1 (the stock teal was 1.8:1 on white).
- Files bin: its columns fit their content, so German's "Wiederherstellen" is
  no longer clipped.
- BrowserGym's `task_seed` follows the top-level `seed` instead of a fixed
  42, so a run has one seed. OpenApps tasks are deterministic and ignore it.

## [2.0.0] - 2026-10-23

**Realism.** Every app now looks and behaves like the product it imitates,
under every theme, layout and device. Two new apps (OpenBanking, OpenUI) join
the five from the paper, the online shop runs without Java, and cross-app
tasks can carry a value from one app to another. Observations differ from
1.0.0 on every page, so 1.0.0 numbers are not comparable with 2.0.0 ones;
reproduce the paper from [`v1.0-paper`](#100---2026-09-08).

### Added

- **OpenBanking**: an app for business deposit accounts and a credit card. It
  has a ledger with filters, search and "See more activity", account and card
  numbers that stay masked until clicked, and a statement cycle. It comes with
  its own task set (#85).
- **Card payments in the shop.** Checkout charges an OpenBanking card and
  refuses expired cards, wrong card details and charges over the credit limit
  (beyond a small grace amount). Cross-app purchase tasks score both apps
  (#86).
- **OpenUI** (`/uilibrary`), a gallery of the shared component library whose
  state can be scored. It is off by default (#83).
- **Themes**: one shared design-token theme for all apps (`apps/theme=`), with
  a per-app override (`apps.<app>.theme=`). Ships `default`, `dark`, `mono`,
  `solarized`, `material`, `bootstrap`, `colorblind`, `challenging_font`,
  `vscode_dark`, `meta` and `meta_dark` (#72).
- **Layouts** per app, varied independently of the theme: kanban todo, agenda-
  or sidebar-first calendar, split or compact messenger, left or bottom map
  panel, right-hand or top file tree, card-list ledger, grid or table shop
  (#72, #82).
- **Desktop shell** start page: toolbar, clock, weather, a light/dark toggle,
  a launcher menu and pinnable apps over a generated wallpaper. On a phone it
  becomes a home screen (#83, #85).
- **Devices** (`device=desktop|laptop|tablet|phone`): viewport, input model
  and composition per form factor (#83, #85).
- **Window chrome** on every page: a title bar with minimise, maximise and
  close, a dock of pinned apps, and an animated agent cursor
  (`apps/chrome=default|windows|none`). Also episode video recording
  (`record_video=True`) (#85).
- **Abstention**: an opt-in agent config that can ask the user
  (`send_msg_to_user`) or decline (`report_infeasible`), and an
  `AbstentionTask` that scores whether the agent acted, asked or stopped
  (#91).
- **Dev server** with hot reloading for app development (#76).
- **Realism sweep** (#98):
  - Banking: icon-and-text Copy buttons for account, routing and card numbers.
  - Code editor: offline syntax highlighting that follows the file's language
    and can be switched from the Language picker.
  - App icons: a new set of Black Tie–style SVG icons in colour and greyscale,
    plus bare versions of the same glyphs in the launcher menu.
  - Shop: two past orders seeded by default.

### Changed

- **Online shop rewritten in Python** on SQLite full-text search. It needs no
  JDK and no dataset download, is on by default, and ships a 999-product
  catalog (#78).
- The **start page defaults to the desktop shell**; the 1.0.0 tile grid stays
  available as `apps/start_page/layout=gallery` (#85).
- The per-app `appearance` group is replaced by `theme` and `layout` (#72).
- **Desktop icons removed**: pinned apps live in the dock, and the pinned-app
  UI questions now ask about the dock (#98).
- **Maps** dark and mono themes use Esri's gray canvases (#98).
- Hydra configs **ship inside the wheel**, so OpenApps works as an installed
  dependency (#96).
- `wait()` sleeps 3 seconds and is no longer rejected as an invalid action
  (#91).

### Fixed

- Opening an account in OpenBanking no longer drops the title bar and dock
  (#98).
- Static files are served only under `/assets/`. Code-editor files ending in
  `.yaml`, `.js`, `.css` or `.txt` used to open blank and fail to save (#98).
- Dark mode in the desktop shell: icon buttons and the weather chip no longer
  render black on the dark toolbar (#98).
- The agent cursor follows `cursor.form_factors` again, so phones show no
  cursor (#97, #98).
- Parallel runs: each `conduct.sh` run gets its own port window, logs and
  databases (#88). Command-line overrides reach every parallel run (#90).
  Cleanup stops the web app's whole process group (#89).
- The preview window fits the screen, and the agent cursor is hidden from
  people browsing and on phones (#87).

### Removed

- CartoDB basemaps (#98).
- The `appearance` config group, replaced by `theme` and `layout` (#72).
- The Java 21 and dataset prerequisites for the online shop (#78).

### Docs

- Environment variables and the `internal-*` SLURM configs are documented in
  the README (#77). `v1.0-paper` is pinned as the reproducibility tag (#79).

## [1.0.0] - 2026-09-08

The release behind *OpenApps: Simulating Environment Variations to Measure
UI-Agent Reliability* ([arXiv:2511.20766](https://arxiv.org/abs/2511.20766)).
Tagged `v1.0-paper`. Check it out to reproduce the paper's results.

### Added

- Seven apps (todo, calendar, messenger, maps, code editor, online shop and
  the start page), each rewarding from its own state.
- Variation axes: per-app appearance and content (German, Mandarin, long,
  misleading and adversarial descriptions), adversarial pop-ups, and goal
  phrasings.
- Tasks: the original set, user-goal variations, navigation tasks and the
  longer-horizon composite set (#4, #8, #18, #42, #54).
- Agent harness on BrowserGym and AgentLab, with OpenAI, Azure, Bedrock,
  Gemini and self-hosted vLLM models. Includes computer-use agents, Qwen3.6-VL
  and UI-TARS adapters, and per-model coordinate spaces (#14, #64, #71).
- Parallel sweeps, locally and on SLURM through submitit, with W&B tracking
  (#13, #17, #66).
- OpenApps as an MCP server (#19).
- Approximate (10 km) coordinate matching for map rewards (#22).
- Variation screenshot and set-of-marks utilities (#15, #16).

[Unreleased]: https://github.com/facebookresearch/OpenApps/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/facebookresearch/OpenApps/compare/v1.0-paper...v2.0.0
[1.0.0]: https://github.com/facebookresearch/OpenApps/releases/tag/v1.0-paper
