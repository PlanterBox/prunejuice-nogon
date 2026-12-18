# prunejuice-nogon

A [PruneJuice](https://github.com/PlanterBox/prunejuice) plugin: label-scoped Nogon search and the gated one-way
wiki mirror (the port of workon's FEAT-12). Decision: ADR-021 rev 3, decision 16, in the prunejuice repo.

## Install

PruneJuice is private and not on PyPI, so install it from a checkout or the git URL.

```sh
# from local checkouts of both repos (--no-sources: use the local prunejuice, not the git source in pyproject)
uv tool install --no-sources --editable /path/to/prunejuice --with-editable /path/to/prunejuice-nogon

# or from git
uv tool install "prunejuice @ git+https://github.com/PlanterBox/prunejuice" \
  --with "prunejuice-nogon @ git+https://github.com/PlanterBox/prunejuice-nogon"
```

Check with `prj plugins`. Develop: `uv sync && uv run pytest && uv run ruff check .` (`pyproject.toml` takes
`prunejuice` from a git branch). License: MIT.

Enable per team (`teams.<T>.plugins = ["nogon"]`) and set the team properties `nogon.label`, `nogon.server`
and optionally `nogon.alias` (display only) and `nogon.boundary` (credential account for search).

## Config: `<config dir>/plugins/nogon.toml`

Enrollment and machine settings live here, never in the catalog or AGENTS.md.

```toml
schema_version = 1

[machine]                                     # all optional
search_helper = "/abs/path/to/scripts/nogon"  # trusted search helper (required for `search`)
wiki_python = "/abs/path/to/python"           # the `wiki` tool's interpreter; default: its shebang
receiver = "/usr/local/libexec/workon-nogon-receive"

[teams.planterbox.wikis.planterbox]           # one enrolled wiki per team in v1
host = "nogon.example.com"             # the mirror's SSH host (authoritative for sync)
label = "planterbox"                          # mirrors to /srv/<label>/wiki/ (authoritative for sync)
slug = "planterbox"                           # receiver slug (the remote marker binds it); default: team slug
pages = ["entities/prunejuice.md"]            # exact relative paths, no globs
```

`prj nogon import-workon` (plan; `--write` to create) imports workon's `nogon-wikis.json` once
(host/label from workon's `projects.json`; every workon slug is mapped to a team/wiki with `--map SLUG=TEAM/WIKI`, e.g. `--map riverside-choir=riverside-choir/rc`).

## Commands

| Command | |
|---|---|
| `prj nogon sync --team T [--write] [--json]` | plan (gate + stage, no network) or mirror; `--write` deletes remote files not enrolled |
| `prj nogon search --team T TERM… [--limit N] [--json]` | `label:<label>` scoped; each hit's `label` is verified |
| `prj nogon status [--json]` | offline |
| `prj nogon import-workon [--write]` | one-time enrollment import (machine scope) |

Exit codes: 0 ok · 1 no match / failed plan / failed read / transfer failed after it started (the remote may be
partial) · 2 usage or the team does not list `nogon` · 4 a write refused before anything was transferred.

Tests are offline: `tests/conftest.py` fakes the wiki policy and every external call (`transport.RUNNER`).
