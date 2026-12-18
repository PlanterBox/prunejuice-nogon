"""`<config dir>/plugins/nogon.toml`: the enrollment and the machine settings (ADR-021, decision 16).

```toml
schema_version = 1

[machine]                       # all optional
search_helper = "/abs/path/to/scripts/nogon"   # the trusted search helper
wiki_python = "/abs/path/to/python"            # the `wiki` tool's interpreter (default: its shebang)
receiver = "/usr/local/libexec/workon-nogon-receive"

[teams.<team>.wikis.<wiki>]     # one enrolled wiki per team in v1; this file owns the mirror destination
host = "<nogon host>"           # the SSH host (a hostname, or an http(s) origin reduced to its host)
label = "<label>"               # mirrors to /srv/<label>/wiki/ on that host
slug = "<receiver slug>"        # optional; default: the team slug. The remote marker binds it.
pages = ["entities/x.md", ...]  # exact relative paths, no globs
```

Only the enrollment of the team an action runs for is ever used. Nothing here is rendered into AGENTS.md.
"""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from prunejuice import paths
from prunejuice.plugins.api import SLUG_RE

from . import grammar

DEFAULT_RECEIVER = "/usr/local/libexec/workon-nogon-receive"
FILE = "nogon.toml"


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class Machine:
    search_helper: str | None = None
    wiki_python: str | None = None
    receiver: str = DEFAULT_RECEIVER


@dataclass(frozen=True)
class Enrollment:
    team: str
    wiki: str
    slug: str
    label: str
    host: str
    pages: tuple[str, ...]


def ownership_conflict(enr: Enrollment, pool) -> bool:
    """The one ownership rule (sync and import share it): a destination (host + label) and a receiver slug
    belong to exactly one enrollment, because a second owner's `--delete` would remove the first one's pages.
    True if any enrollment of `pool` other than `enr` itself (same team + wiki) claims either."""
    return any(
        (o.team, o.wiki) != (enr.team, enr.wiki)
        and ((o.host, o.label) == (enr.host, enr.label) or o.slug == enr.slug)
        for o in pool
    )


@dataclass(frozen=True)
class Config:
    path: Path
    exists: bool = False
    machine: Machine = field(default_factory=Machine)
    enrollments: tuple[Enrollment, ...] = ()

    def for_team(self, team: str) -> list[Enrollment]:
        return [e for e in self.enrollments if e.team == team]


def config_path() -> Path:
    return paths.plugin_config_dir() / FILE


def _abs(value: object, where: str) -> str:
    if not isinstance(value, str) or not os.path.isabs(value) or "\0" in value:
        raise ConfigError(f"{where} must be an absolute path")
    return value


def load(path: Path | None = None) -> Config:
    """The parsed file; a missing file is an empty config. Raises ConfigError (with no values) otherwise."""
    path = path or config_path()
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return Config(path)
    except OSError as e:
        raise ConfigError(f"{path}: unreadable ({type(e).__name__})") from e
    try:
        data = tomllib.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, tomllib.TOMLDecodeError) as e:
        raise ConfigError(f"{path}: not valid TOML ({type(e).__name__})") from e
    where = str(path)
    if set(data) - {"schema_version", "machine", "teams"}:
        raise ConfigError(f"{where}: unknown top-level key (allowed: schema_version, machine, teams)")
    if data.get("schema_version") != 1:
        raise ConfigError(f"{where}: schema_version must be 1")
    m = data.get("machine", {})
    if not isinstance(m, dict) or set(m) - {"search_helper", "wiki_python", "receiver"}:
        raise ConfigError(f"{where}: [machine] takes only search_helper, wiki_python and receiver")
    receiver = _abs(m["receiver"], "machine.receiver") if "receiver" in m else DEFAULT_RECEIVER
    if not grammar.RECEIVER_RE.fullmatch(receiver):
        raise ConfigError(f"{where}: machine.receiver has characters outside letters, digits and . _ / -")
    machine = Machine(
        _abs(m["search_helper"], "machine.search_helper") if "search_helper" in m else None,
        _abs(m["wiki_python"], "machine.wiki_python") if "wiki_python" in m else None,
        receiver,
    )
    teams = data.get("teams", {})
    if not isinstance(teams, dict):
        raise ConfigError(f"{where}: [teams] must be a table")
    out: list[Enrollment] = []
    for team, block in sorted(teams.items()):
        if not SLUG_RE.match(team) or not isinstance(block, dict) or set(block) - {"wikis"}:
            raise ConfigError(f"{where}: teams.<team> must be a slug holding only 'wikis'")
        wikis = block.get("wikis", {})
        if not isinstance(wikis, dict):
            raise ConfigError(f"{where}: teams.{team}.wikis must be a table")
        for wiki, w in sorted(wikis.items()):
            at = f"teams.{team}.wikis.{wiki}"
            if (
                not SLUG_RE.match(wiki)
                or not isinstance(w, dict)
                or set(w) - {"slug", "pages", "host", "label"}
            ):
                raise ConfigError(f"{where}: {at} takes only host, label, slug and pages")
            slug = w.get("slug", team)
            if grammar.name_problem(slug, "the receiver slug"):
                raise ConfigError(f"{where}: {at}.slug is not a safe name")
            label = w.get("label")
            if grammar.label_problem(label):
                raise ConfigError(f"{where}: {at}.label is missing or not a safe directory name")
            try:
                host = grammar.server_host(w.get("host"))
            except ValueError:
                raise ConfigError(f"{where}: {at}.host is missing or not a usable hostname") from None
            pages = w.get("pages")
            if not isinstance(pages, list) or not all(isinstance(p, str) for p in pages):
                raise ConfigError(f"{where}: {at}.pages must be a list of strings")
            out.append(Enrollment(team, wiki, slug, label, host, tuple(pages)))
    return Config(path, True, machine, tuple(out))
