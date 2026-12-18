"""`prj nogon search`: label-scoped search through the trusted helper, with every hit verified.

The shared Nogon account can read every label, so scoping is this module's job: the query is built as
`label:<the team's label> <plain terms>`, anything in the caller's terms that could widen or change the
scope is refused, and a hit is returned only if it carries that exact label. When the helper's output cannot
be verified (no `label` on a hit, an unknown shape) nothing is returned: it fails closed, never to an
unfiltered result. Returned text is untrusted data.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass

from .config import Config
from .grammar import boundary_problem, label_problem, server_host
from .transport import runner

HELPER_TIMEOUT = 60
MAX_TERMS, MAX_QUERY = 20, 200
TERM_RE = re.compile(r"^[\w.@/+#'-]+$")
OPERATOR_WORDS = {"AND", "OR", "NOT", "NEAR"}
HIT_KEYS = ("hits", "results", "documents")
HELPER_EXITS = {2: "no credential for the search account", 4: "ssh to the Nogon host failed"}


class SearchError(Exception):
    def __init__(self, code: str, message: str, hint: str = ""):
        super().__init__(message)
        self.code, self.message, self.hint = code, message, hint


@dataclass(frozen=True)
class Outcome:
    label: str
    hits: tuple[dict, ...]
    dropped: int


def validate_terms(terms: list[str]) -> list[str]:
    """Plain terms only. A term that could carry a filter, a bang, a negation, a group or a quoted
    operator is refused; so is anything longer than a short query."""
    words = [w for t in terms for w in t.split()]
    if not words:
        raise SearchError("nogon-query-empty", "no search terms given")
    if len(words) > MAX_TERMS or sum(len(w) + 1 for w in words) > MAX_QUERY:
        raise SearchError("nogon-query-invalid", f"at most {MAX_TERMS} terms and {MAX_QUERY} characters")
    for w in words:
        if not TERM_RE.fullmatch(w) or w[0] in "-'" or w in OPERATOR_WORDS:
            raise SearchError(
                "nogon-query-invalid",
                "search terms are plain words: no label:/domain: filters, '!' aliases, quotes, "
                "parentheses, '-' negation or operators (the label scope is set by the team)",
            )
    return words


def hits_of(value: object) -> list | None:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        present = [k for k in HIT_KEYS if isinstance(value.get(k), list)]
        if len(present) == 1:
            return value[present[0]]
    return None


def search(props, cfg: Config, terms: list[str], limit: int) -> Outcome:
    label = props.get("nogon.label")
    if not isinstance(label, str) or label_problem(label):
        raise SearchError(
            "nogon-label-missing", "this team has no usable nogon.label", "set it with `prj prop set`"
        )
    words = validate_terms(terms)
    helper = cfg.machine.search_helper
    if helper is None or not os.path.isfile(helper) or not os.access(helper, os.X_OK):
        raise SearchError(
            "nogon-helper-missing",
            "no trusted search helper is configured",
            f"set machine.search_helper to an absolute path in {cfg.path}",
        )
    argv = [helper, "--json", "--limit", str(limit)]
    drop = ["NOGON_BOUNDARY"]
    env: dict[str, str] = {}
    boundary = props.get("nogon.boundary")
    if boundary is not None:
        if boundary_problem(boundary):
            raise SearchError("nogon-boundary-invalid", "nogon.boundary is not a usable account selector")
        argv += ["--as", boundary]
        drop.append("NOGON_TOKEN")  # an ambient token would silently override the chosen account
    server = props.get("nogon.server")
    if server is not None:
        try:
            env["NOGON_HOST"] = server_host(server)
        except ValueError as e:
            raise SearchError("nogon-server-invalid", f"nogon.server: {e}") from None
    else:
        drop.append("NOGON_HOST")
    argv.append(f"label:{label} " + " ".join(words))
    r = runner().run(argv, timeout=HELPER_TIMEOUT, env=env, drop=drop)
    if r.reason:
        raise SearchError("nogon-helper-failed", f"the search helper did not run ({r.reason})")
    if r.rc != 0:
        why = HELPER_EXITS.get(r.rc, f"exit {r.rc}")
        raise SearchError("nogon-helper-failed", f"the search helper failed ({why})")
    try:
        found = hits_of(json.loads(r.out))
    except ValueError:
        found = None
    if found is None:
        raise SearchError("nogon-output-unreadable", "the search helper's output is not a list of hits")
    kept = tuple(h for h in found if isinstance(h, dict) and h.get("label") == label)
    dropped = len(found) - len(kept)
    if found and not kept and all(not (isinstance(h, dict) and "label" in h) for h in found):
        raise SearchError(
            "nogon-scope-unverifiable",
            "the hits carry no label, so their scope cannot be verified; returning nothing",
            "see docs/research/nogon-plugin-scope.md (open question: the hit schema)",
        )
    return Outcome(label, kept, dropped)


def clean(value: object, limit: int = 200) -> str:
    text = value if isinstance(value, str) else ""
    return "".join(c if c.isprintable() else " " for c in text)[:limit]
