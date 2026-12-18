"""Value grammar shared by the property checks, validation, sync and search."""

from __future__ import annotations

import re

NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")  # labels, receiver slugs, boundaries
HOST_RE = re.compile(
    r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*$"
)
ALIAS_RE = re.compile(r"^![A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RESERVED_DESTINATIONS = ("home", "work")  # the human's personal and client browsing labels
ALLOWED_DIRS = ("entities", "concepts", "decisions", "comparisons", "queries")
MAX_PAGES = 500
RECEIVER_RE = re.compile(r"^/[A-Za-z0-9._/-]+$")


def name_problem(value: object, what: str) -> str | None:
    if not isinstance(value, str) or not value:
        return f"{what} must be a non-empty string"
    if len(value) > 64 or not NAME_RE.fullmatch(value) or ".." in value:
        return f"{what} must be 1-64 letters, digits, '.', '_' or '-', starting with a letter or digit"
    return None


def label_problem(value: object) -> str | None:
    return name_problem(value, "a Nogon label")


def boundary_problem(value: object) -> str | None:
    return name_problem(value, "a credential boundary")


def alias_problem(value: object) -> str | None:
    if not isinstance(value, str) or not ALIAS_RE.fullmatch(value):
        return "a Nogon alias is '!' followed by a short name (letters, digits, '.', '_', '-')"
    return None


def server_host(value: object) -> str:
    """The SSH host a `nogon.server` value stands for. Accepts a hostname or an http(s) origin and reduces
    it to the host; raises ValueError (with a reason, never the value) for anything else."""
    if not isinstance(value, str) or not value:
        raise ValueError("the server must be a non-empty string")
    if any(c.isspace() or ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError("the server contains whitespace or a control character")
    host = value
    if "://" in value:
        scheme, _, rest = value.partition("://")
        if scheme not in ("http", "https"):
            raise ValueError("the server scheme must be http or https")
        authority, slash, tail = rest.partition("/")
        if (slash and tail) or "?" in rest or "#" in rest:
            raise ValueError("the server must be a bare origin (no path, query or fragment)")
        if "@" in authority:
            raise ValueError("the server must not carry credentials")
        host, _, port = authority.partition(":")
        if port and not (port.isdigit() and 0 < int(port) < 65536):
            raise ValueError("the server port is not valid")
    if len(host) > 253 or not HOST_RE.fullmatch(host):
        raise ValueError("the server is not a usable hostname")
    return host.lower()


def server_problem(value: object) -> str | None:
    try:
        server_host(value)
    except ValueError as e:
        return str(e)
    return None


def page_problems(pages: object) -> list[tuple[str, str]]:
    """Shape problems of an enrolled page list as (entry reference, code). Names are never echoed: they may
    be secret-shaped. The gate re-checks all of this, plus content, on every sync."""
    if not isinstance(pages, (list, tuple)) or not pages:
        return [("", "pages-empty")]
    if len(pages) > MAX_PAGES:
        return [("", "pages-too-many")]
    out: list[tuple[str, str]] = []
    seen: set[str] = set()
    for i, rel in enumerate(pages):
        ref = f"entry[{i}]"
        if not isinstance(rel, str) or not rel:
            out.append((ref, "bad-path"))
            continue
        parts = rel.split("/")
        if (
            rel.startswith("/")
            or "\\" in rel
            or "\0" in rel
            or any(p in ("", ".", "..") or p.startswith(".") for p in parts)
            or len(parts) < 2
            or parts[0] not in ALLOWED_DIRS
            or not rel.endswith(".md")
        ):
            out.append((ref, "path-not-allowed"))
        elif rel in seen:
            out.append((ref, "duplicate-path"))
        seen.add(rel)
    return out
