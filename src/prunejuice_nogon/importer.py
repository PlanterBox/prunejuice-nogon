"""`prj nogon import-workon`: the one-time import of workon's `nogon-wikis.json` into `nogon.toml`.

Plan by default; `--write` creates or extends the file (an existing, different enrollment is never
overwritten). Only the slugs in the map are imported, and each keeps its workon slug as the receiver slug,
because the remote marker binds it. Machine-scope: it reads the catalog only to confirm that the mapped
team and wiki exist, and writes nothing but `nogon.toml`.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
from collections import Counter
from pathlib import Path

import tomlkit

from prunejuice import paths

from . import grammar
from .config import ConfigError, Enrollment, config_path, load, ownership_conflict

# No built-in mapping: every workon slug is mapped with `--map SLUG=TEAM/WIKI`.
DEFAULT_MAP: dict[str, tuple[str, str]] = {}


def workon_source() -> Path:
    return paths.home() / ".config" / "workon" / "nogon-wikis.json"


def projects_source() -> Path:
    return paths.home() / ".config" / "workon" / "projects.json"


def read_destinations(path: Path | None = None) -> dict[str, tuple[str, str] | None]:
    """workon slug -> (host, label) from `projects.json` (`projects.<slug>.nogon.{label,server}`, the server
    defaulting to `defaults.nogon.server`); None when it cannot be resolved. Nothing else is read."""
    path = path or projects_source()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        projects = data["projects"]
        default = (data.get("defaults") or {}).get("nogon", {}).get("server")
    except (OSError, ValueError, KeyError, AttributeError) as e:
        raise ConfigError(f"{path}: unreadable or not a workon projects file ({type(e).__name__})") from e
    out: dict[str, tuple[str, str] | None] = {}
    for slug, block in projects.items() if isinstance(projects, dict) else ():
        nogon = block.get("nogon") if isinstance(block, dict) else None
        nogon = nogon if isinstance(nogon, dict) else {}
        label = nogon.get("label")
        try:
            host = grammar.server_host(nogon.get("server") or default)
        except ValueError:
            out[slug] = None
            continue
        out[slug] = (host, label) if not grammar.label_problem(label) else None
    return out


def read_workon(path: Path) -> dict[str, list[str]]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"{path}: unreadable ({type(e).__name__})") from e
    if (
        not isinstance(data, dict)
        or data.get("schema_version") != 1
        or not isinstance(data.get("projects"), dict)
        or set(data) - {"schema_version", "projects"}
    ):
        raise ConfigError(f"{path}: expected {{schema_version: 1, projects: {{...}}}}")
    out: dict[str, list[str]] = {}
    for slug, block in data["projects"].items():
        pages = block.get("pages") if isinstance(block, dict) and set(block) <= {"pages"} else None
        if not isinstance(pages, list) or not all(isinstance(p, str) and p for p in pages):
            raise ConfigError(f"{path}: project '{slug}' must hold only a list of pages")
        out[slug] = list(pages)
    return out


def parse_map(items: list[str]) -> dict[str, tuple[str, str]]:
    out = dict(DEFAULT_MAP)
    for item in items:
        slug, _, dest = item.partition("=")
        team, _, wiki = dest.partition("/")
        if not slug or not team or not wiki:
            raise ConfigError("--map expects SLUG=TEAM/WIKI")
        out[slug] = (team, wiki)
    return out


def plan(source: dict[str, list[str]], mapping, cat, dest) -> list[dict]:
    """One row per mapped slug present in the source, plus skipped ones; never page names."""
    existing = {(e.team, e.wiki): e for e in load().enrollments}
    incoming = Counter(mapping[s] for s in source if s in mapping)
    proposed = [
        Enrollment(mapping[s][0], mapping[s][1], s, dest[s][1], dest[s][0], tuple(source[s]))
        for s in source
        if s in mapping and dest.get(s)
    ]
    pool = [*existing.values(), *proposed]  # what the file would hold: the sync ownership rule runs over it
    rows = []
    for slug in sorted(source):
        if slug not in mapping:
            rows.append({"slug": slug, "status": "skipped", "reason": "no team/wiki mapping"})
            continue
        team, wiki = mapping[slug]
        row = {
            "slug": slug,
            "team": team,
            "wiki": wiki,
            "pages": len(source[slug]),
            "pages_list": source[slug],
        }
        if dest.get(slug):
            row["host"], row["label"] = dest[slug]
        if team not in cat.teams or wiki not in cat.teams[team].wikis:
            row.update(status="skipped", reason=f"the catalog has no wiki '{wiki}' in team '{team}'")
        elif incoming[(team, wiki)] > 1:
            row.update(status="refused", reason="another slug maps to the same team/wiki")
        elif dest.get(slug) is None:
            row.update(status="refused", reason="no host/label resolves for it in workon's projects.json")
        elif ownership_conflict(Enrollment(team, wiki, slug, dest[slug][1], dest[slug][0], ()), pool):
            row.update(
                status="refused",
                reason="its destination or receiver slug would be owned twice (ownership rule)",
            )
        elif grammar.name_problem(slug, "the receiver slug"):
            row.update(status="refused", reason="the slug is not a safe receiver name")
        elif bad := grammar.page_problems(source[slug]):
            row.update(status="refused", reason="; ".join(f"{r or '-'} {c}" for r, c in bad))
        elif (team, wiki) in existing:
            e = existing[(team, wiki)]
            same = (list(e.pages), e.slug, e.host, e.label) == (source[slug], slug, *dest[slug])
            row.update(status="unchanged" if same else "conflict")
            if not same:
                row["reason"] = "an enrollment already exists and differs; edit nogon.toml by hand"
        else:
            row["status"] = "import"
        rows.append(row)
    return rows


def lock_path() -> Path:
    """Next to the file it guards, so every writer of that file shares it whatever its state dir."""
    p = config_path()
    return p.with_name(p.name + ".lock")


@contextlib.contextmanager
def locked():
    """Same-machine lock around the read-check-replace of nogon.toml (a second `import-workon --write`)."""
    p = lock_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ConfigError("another `prj nogon import-workon --write` is running") from None
        yield
    finally:
        os.close(fd)


def apply(source, mapping, cat, dest) -> tuple[list[dict], bool]:
    """Under the lock, plan again from the file as it is now and write only if nothing conflicts."""
    with locked():
        rows = plan(source, mapping, cat, dest)
        if any(r["status"] in ("conflict", "refused") for r in rows) or not any(
            r["status"] == "import" for r in rows
        ):
            return rows, False
        write(rows)
        return rows, True


def write(rows: list[dict]) -> None:
    path = config_path()
    try:
        doc = tomlkit.parse(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        doc = tomlkit.document()
        doc["schema_version"] = 1
    for r in rows:
        if r["status"] != "import":
            continue
        teams = doc.setdefault("teams", tomlkit.table(True))
        t = teams.setdefault(r["team"], tomlkit.table(True))
        wikis = t.setdefault("wikis", tomlkit.table(True))
        w = tomlkit.table()
        w["host"] = r["host"]
        w["label"] = r["label"]
        w["slug"] = r["slug"]
        w["pages"] = tomlkit.array()
        w["pages"].multiline(True)
        for p in r["pages_list"]:
            w["pages"].append(p)
        wikis[r["wiki"]] = w
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp{os.getpid()}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(tomlkit.dumps(doc))
    os.replace(tmp, path)
