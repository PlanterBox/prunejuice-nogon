"""`validate_team` and `validate_machine`: local checks only (no network, Keychain, ssh or page reads)."""

from __future__ import annotations

import os
import re
import shutil
from pathlib import Path

from prunejuice.errors import fail, warn

from . import grammar
from .config import ConfigError, load
from .transport import runner

LEGACY_KEYS = ("nogon.labels",)


def _marked(root: Path) -> bool:
    try:
        lines = (root / "SCHEMA.md").read_text(encoding="utf-8-sig").splitlines()
    except (OSError, UnicodeDecodeError):
        return False
    if not lines or lines[0].rstrip() != "---":
        return False
    found = False
    for line in lines[1:]:
        if line.rstrip() == "---":
            return found
        if re.match(r"""^wiki:\s*(?:'project-wiki/1'|"project-wiki/1"|project-wiki/1)\s*$""", line):
            found = True
    return False


def team_findings(ctx):
    team, props, out = ctx.team, ctx.team_properties, []
    for key in LEGACY_KEYS:
        if key in props:
            both = " and nogon.label" if "nogon.label" in props else ""
            out.append(
                warn(
                    team,
                    "nogon-legacy-key",
                    f"{key}{both} is set; v1 uses one singular nogon.label",
                    "keep a single nogon.label",
                )
            )
    label = props.get("nogon.label")
    if label is None:
        out.append(
            warn(
                team,
                "nogon-label-missing",
                "the team lists nogon but has no nogon.label",
                f"prj prop set nogon.label <label> --team {team}",
            )
        )
    try:
        cfg = load()
    except ConfigError as e:
        return [*out, fail(team, "nogon-config-invalid", str(e))]
    enrolled = cfg.for_team(team)
    if not enrolled:
        return out  # a search-only team is normal
    if len(enrolled) > 1:
        out.append(
            fail(
                team, "nogon-enrollment-ambiguous", "more than one wiki is enrolled; v1 mirrors one per team"
            )
        )
    enr = enrolled[0]
    visible = {w.name: w for w in ctx.wikis}
    if enr.wiki not in visible:
        out.append(
            fail(
                team,
                "nogon-wiki-unknown",
                f"the enrollment names wiki '{enr.wiki}', which team {team} does not have",
            )
        )
    else:
        root = Path(visible[enr.wiki].path)
        if os.path.islink(root) or not root.is_dir() or not _marked(root):
            out.append(
                fail(
                    team,
                    "nogon-wiki-unmarked",
                    f"wiki '{enr.wiki}' is not a real, marked project-wiki/1 wiki",
                )
            )
    for ref, code in grammar.page_problems(list(enr.pages)):
        out.append(fail(team, "nogon-pages-invalid", f"{ref or 'pages'}: {code}"))
    if enr.label in grammar.RESERVED_DESTINATIONS:
        out.append(fail(team, "nogon-label-reserved", f"label '{enr.label}' is never a mirror destination"))
    server = props.get("nogon.server")
    host = None
    if isinstance(server, str):
        try:
            host = grammar.server_host(server)
        except ValueError:
            pass
    if (label is not None and label != enr.label) or (host is not None and host != enr.host):
        out.append(
            warn(
                team,
                "nogon-destination-mismatch",
                "the enrollment's host/label differ from the team's nogon.server/nogon.label (search scope)",
                "the mirror follows nogon.toml; align the two if that is not intended",
            )
        )
    return out


def machine_findings():
    out = []
    try:
        cfg = load()
    except ConfigError as e:
        return [fail("nogon", "nogon-config-invalid", str(e))]
    helper = cfg.machine.search_helper
    if helper is None or not os.access(helper, os.X_OK):
        out.append(
            warn(
                "nogon",
                "nogon-helper-missing",
                "no executable search helper is configured",
                f"set machine.search_helper in {cfg.path}",
            )
        )
    if cfg.enrollments:
        for tool in ("ssh", "rsync"):
            if shutil.which(tool) is None:
                out.append(warn("nogon", f"nogon-{tool}-missing", f"{tool} is not on PATH"))
        if shutil.which("rsync"):
            r = runner().run(["rsync", "--version"], timeout=10)
            if r.ok and "openrsync" not in (r.out + r.err).lower():
                out.append(
                    warn(
                        "nogon",
                        "nogon-rsync-incompatible",
                        "rsync is not macOS openrsync; the receiver accepts only openrsync's server argv",
                    )
                )
        if cfg.machine.wiki_python is None and shutil.which("wiki") is None:
            out.append(
                warn(
                    "nogon", "nogon-wiki-missing", "the `wiki` tool (the gate's interpreter) is not installed"
                )
            )
    return out
