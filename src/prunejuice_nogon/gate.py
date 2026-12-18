"""The publication gate and snapshot for `prj nogon sync`. Ported from workon's `nogon_gate.py`.

Runs under the `wiki` tool's own interpreter, as a standalone script (`<wiki-python> -I gate.py`, so it
imports nothing from prj), with a JSON request on stdin:
  {"wiki": "<abs wiki root>", "pages": ["entities/x.md", ...], "staging": "<abs dir>"}
and prints one JSON object:
  {"ok": bool, "files": [{"path","bytes","sha256"}], "problems": [{"path","code","line"?}]}.
It never prints matched text. Fail closed: any problem refuses everything and leaves nothing in staging. The
bytes that passed the scans are the bytes written to staging (each page is read once).

`run(req, core)` takes the policy module (`project_wiki.core`) as an argument so tests can supply a fake one.
"""

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

ALLOWED_DIRS = ("entities", "concepts", "decisions", "comparisons", "queries")
MAX_BYTES = 1_000_000
MAX_PAGES = 500


def run(req, core):
    out = {"ok": False, "files": [], "problems": []}
    problems = out["problems"]

    def bad(path, code, line=None):
        p = {"path": path, "code": code}
        if line is not None:
            p["line"] = line
        problems.append(p)

    try:
        wiki = Path(req["wiki"])
        pages = req["pages"]
        staging = Path(req["staging"])
    except Exception:
        bad("", "bad-request")
        return finish(out)
    try:
        if wiki.is_symlink():
            bad("", "wiki-root-symlink")
            return finish(out)
        if not wiki.is_dir():
            bad("", "wiki-missing")
            return finish(out)
        root = Path(os.path.realpath(wiki))
        if not _marked(root):
            bad("", "wiki-marker-missing")
            return finish(out)
        core.check_layout(root)
        roots, _warn = core.w01_state()
        if not roots:
            bad("", "w01-gate-unconfigured")  # fail closed
            return finish(out)
        if core.in_w01(root):
            bad("", "wiki-in-w01")
            return finish(out)
        core.deny_rules()  # raises if unreadable/invalid
    except Exception:
        bad("", "gate-error")
        return finish(out)

    if not isinstance(pages, list) or not pages or len(pages) > MAX_PAGES:
        bad("", "bad-page-list")
        return finish(out)

    seen, payload = set(), {}
    for idx, rel in enumerate(pages):
        if not isinstance(rel, str):
            bad(f"entry[{idx}]", "bad-path")
            continue
        # scan the raw name before it is rendered or opened; never echo a flagged name
        nm = [("secret:" + n, ln) for n, ln in core.scan_text(rel)]
        nm += [(f"deny-rule-{r}", ln) for r, ln in core.scan_deny(rel)]
        nm += [("w01-token", ln) for ln in core.w01_token_lines(rel)]
        if nm:
            for code, _ln in nm:
                bad(f"entry[{idx}]", "name-" + code)
            continue
        if rel in seen:
            bad(rel, "duplicate-path")
            continue
        seen.add(rel)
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
            bad(rel, "path-not-allowed")
            continue
        cur = root
        try:
            for p in parts:
                cur = cur / p
                if cur.is_symlink():
                    raise ValueError("symlink")
            st = os.lstat(cur)
            if not stat.S_ISREG(st.st_mode):
                raise ValueError("not-regular")
            if st.st_size > MAX_BYTES:
                bad(rel, "too-large")
                continue
            if not core.inside(Path(os.path.realpath(cur)), root):
                raise ValueError("escape")
            if core.in_w01(Path(os.path.realpath(cur))):
                bad(rel, "in-w01")
                continue
            data = cur.read_bytes()
        except ValueError as e:
            bad(rel, str(e))
            continue
        except OSError:
            bad(rel, "unreadable")
            continue
        if len(data) > MAX_BYTES:
            bad(rel, "too-large")
            continue
        text = core.decode_for_scan(data)
        for name, line in core.scan_text(text):
            bad(rel, "secret:" + name, line)
        for rule, line in core.scan_deny(text):
            bad(rel, f"deny-rule-{rule}", line)
        for line in core.w01_token_lines(text):
            bad(rel, "w01-token", line)
        payload[rel] = data

    if problems:
        return finish(out)

    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True, mode=0o700)
    try:
        for rel, data in sorted(payload.items()):
            dest = staging / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(data)
            out["files"].append({"path": rel, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()})
    except OSError:
        shutil.rmtree(staging, ignore_errors=True)
        out["files"] = []
        bad("", "staging-failed")
        return finish(out)
    out["ok"] = True
    return finish(out)


def _marked(root):
    """Top-level `wiki: project-wiki/1` line inside the closed frontmatter of SCHEMA.md."""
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


def finish(out):
    if out["problems"]:
        out["ok"] = False
        out["files"] = []
    return out


def main():
    try:
        req = json.load(sys.stdin)
    except Exception:
        json.dump({"ok": False, "files": [], "problems": [{"path": "", "code": "bad-request"}]}, sys.stdout)
        return 0
    try:
        from project_wiki import core
    except Exception:
        json.dump(
            {"ok": False, "files": [], "problems": [{"path": "", "code": "gate-unavailable"}]}, sys.stdout
        )
        return 0
    json.dump(run(req, core), sys.stdout)
    return 0


if __name__ == "__main__":
    sys.exit(main())
