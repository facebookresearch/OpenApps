# AGENTS.md

Notes for coding agents (and people) working in this repository.

## Vocabulary

[GLOSSARY.md](GLOSSARY.md) defines the project's terms: app, variation, theme, layout, content
pack, task, goal, episode, job, sweep, seed and more, one meaning each, with the aliases to avoid.
Use those terms in code, configs, docs, commit messages and PR descriptions. When a word could
mean two things (*run*, *seed*, *model*), use the term the glossary gives. If you need a new
term, add it to the glossary in the same change.

## Where things are

- Setup and running: [docs/index.md](docs/index.md) and [docs/installation.md](docs/installation.md).
- Agent configs (`config/agent/`) and how to run them: [docs/agents.md](docs/agents.md).
- Tasks and how they are scored: [docs/tasks.md](docs/tasks.md).
- Every config option, as a launch command: the composer, [docs/composer.md](docs/composer.md).
- Contributing (branches, tests, CLA): [CONTRIBUTING.md](CONTRIBUTING.md).

## Before you open a PR

- `uv run pytest` passes, and new behaviour has a test.
- `uv run ruff check <the files you changed>` adds no new findings (the repo as a whole is not
  lint-clean yet, so don't reformat code you are not changing).
- Docs that describe what you changed are updated in the same PR.
