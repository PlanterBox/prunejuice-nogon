"""`prj nogon sync`: the gated, curated, deletion-capable one-way mirror of enrolled wiki pages (FEAT-12).

Plan (the default) resolves the destination, runs the local gate and stages the exact bytes that passed in a
private temp directory, then discards it; it never touches the network. `--write` repeats that in the same
invocation, takes a same-machine lock, asks the receiver on the Nogon host to `check` the destination, and
only then runs `rsync -r --checksum --delete` from the verified staging. A failure after rsync started may
leave the remote partially updated and is reported as such.
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import tempfile
from dataclasses import dataclass
from pathlib import Path

from prunejuice import paths

from . import gate as gate_script
from . import grammar
from .config import Config, Enrollment, ownership_conflict
from .transport import Result, runner

REMOTE_ROOT = "/srv"
SSH_OPTS = ("-o", "BatchMode=yes", "-o", "ConnectTimeout=10")
GATE_TIMEOUT, CHECK_TIMEOUT, RSYNC_TIMEOUT = 120, 60, 300
SAFE_PATH = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/ -]*$")
SAFE_CODE = re.compile(r"^[A-Za-z0-9:_.-]{1,80}$")


class Refusal(Exception):
    """Nothing was transferred. `lines` are the diagnostics (never a flagged page name)."""

    def __init__(self, code: str, message: str, lines: list[str] | None = None, hint: str = ""):
        super().__init__(message)
        self.code, self.message, self.lines, self.hint = code, message, lines or [message], hint


@dataclass(frozen=True)
class Target:
    team: str
    wiki: str
    wiki_root: str
    slug: str
    label: str
    host: str
    pages: tuple[str, ...]

    @property
    def remote(self) -> str:
        return f"{REMOTE_ROOT}/{self.label}/wiki"


@dataclass(frozen=True)
class Staged:
    root: str
    files: tuple[dict, ...]

    @property
    def bytes(self) -> int:
        return sum(f["bytes"] for f in self.files)


def resolve(ctx, cfg: Config) -> Target:
    """The one destination of the team in `ctx`, from its own enrollment in nogon.toml."""
    found = cfg.for_team(ctx.team)
    if not found:
        raise Refusal(
            "nogon-not-enrolled",
            f"team '{ctx.team}' has no enrolled wiki pages in {cfg.path}",
            hint="enroll pages in nogon.toml (or `prj nogon import-workon`)",
        )
    if len(found) > 1:
        raise Refusal("nogon-enrollment-ambiguous", "more than one wiki is enrolled; v1 mirrors one per team")
    enr: Enrollment = found[0]
    visible = {w.name: w for w in ctx.wikis}
    if enr.wiki not in visible:
        raise Refusal("nogon-wiki-unknown", f"enrolled wiki '{enr.wiki}' is not a wiki of team '{ctx.team}'")
    if (why := _problem(grammar.page_problems(list(enr.pages)))) is not None:
        raise Refusal("nogon-pages-invalid", "the enrolled page list is not usable", why)
    label = enr.label
    if label in grammar.RESERVED_DESTINATIONS:
        raise Refusal("nogon-label-reserved", f"label '{label}' is reserved and never mirrored")
    host = enr.host
    _refuse_shared_destination(cfg, enr)
    root = visible[enr.wiki].path
    if os.path.islink(root):
        raise Refusal("nogon-wiki-symlink", "the wiki root is a symlink; refusing")
    return Target(ctx.team, enr.wiki, root, enr.slug, label, host, enr.pages)


def _refuse_shared_destination(cfg: Config, enr: Enrollment) -> None:
    """One destination (host + label) and one receiver slug belong to exactly one enrollment: a second owner's
    `--delete` would remove the first one's pages. Compared over the enrollments in nogon.toml only (their
    destinations, never their pages, and no catalog read) before anything is staged. The message names no
    other enrollment."""
    if ownership_conflict(enr, cfg.enrollments):
        raise Refusal(
            "nogon-destination-conflict",
            "another enrollment in nogon.toml claims the same destination or receiver slug",
            hint="each enrollment needs its own host + label and its own receiver slug",
        )


def _problem(problems: list[tuple[str, str]]) -> list[str] | None:
    return [f"{ref or '-'} {code}" for ref, code in problems] or None


def wiki_python(cfg: Config) -> str:
    """The interpreter of the installed `wiki` tool (its shebang), or the configured one."""
    py = cfg.machine.wiki_python
    if py is None:
        exe = shutil.which("wiki")
        if not exe:
            raise Refusal("nogon-gate-unavailable", "gate unavailable: the `wiki` tool is not installed")
        try:
            first = Path(exe).read_text(encoding="utf-8", errors="replace").splitlines()[0]
        except (OSError, IndexError):
            raise Refusal("nogon-gate-unavailable", "gate unavailable: cannot read the `wiki` tool") from None
        if not first.startswith("#!"):
            raise Refusal("nogon-gate-unavailable", "gate unavailable: the `wiki` tool has no shebang")
        py = first[2:].strip().split()[0]
    if not os.access(py, os.X_OK):
        raise Refusal("nogon-gate-unavailable", "gate unavailable: the `wiki` interpreter is not executable")
    return py


def run_gate(target: Target, cfg: Config, staging: str) -> Staged:
    """Gate and snapshot into `staging` under the wiki interpreter; verify what it staged."""
    py = wiki_python(cfg)
    req = {"wiki": target.wiki_root, "pages": list(target.pages), "staging": staging}
    r = runner().run(
        [py, "-I", gate_script.__file__],
        input=json.dumps(req),
        timeout=GATE_TIMEOUT,
    )
    if r.reason == "timeout":
        raise Refusal("nogon-gate-unavailable", "the gate timed out")
    if r.rc != 0:  # the gate script exits 0 even when it refuses; anything else is not its answer
        raise Refusal(
            "nogon-gate-unavailable", f"gate unavailable (exit {r.rc if r.rc is not None else '-'})"
        )
    try:
        res = json.loads(r.out)
        if not isinstance(res, dict):
            raise ValueError
    except ValueError:
        raise Refusal("nogon-gate-unavailable", f"gate unavailable (exit {r.rc})") from None
    if res.get("ok") is not True:
        if res.get("ok") is not False or not isinstance(res.get("problems"), list):
            raise Refusal("nogon-gate-unavailable", "the gate's answer is not a valid document")
        lines = []
        for p in res.get("problems", []) if isinstance(res.get("problems"), list) else []:
            if not isinstance(p, dict):
                continue
            path, code = p.get("path", ""), p.get("code", "")
            ref = (
                path
                if isinstance(path, str)
                and (re.fullmatch(r"entry\[\d+\]", path) or SAFE_PATH.fullmatch(path))
                else "entry[?]"
            )
            ln = f":{p['line']}" if isinstance(p.get("line"), int) else ""
            ok_code = code if isinstance(code, str) and SAFE_CODE.fullmatch(code) else "unknown"
            lines.append(f"REFUSED {ref or '-'}{ln} {ok_code}")
        raise Refusal("nogon-gate-refused", "the publication gate refused", lines or ["REFUSED - unknown"])
    if not isinstance(res.get("files"), list) or res.get("problems"):
        raise Refusal("nogon-gate-unavailable", "the gate's answer is not a valid document")
    staged = Staged(staging, tuple(res["files"]))
    verify_staging(staged, target)
    return staged


def verify_staging(staged: Staged, target: Target) -> None:
    """The staging directory holds exactly the enrolled pages, with the bytes the gate recorded."""
    want = {f["path"]: f for f in staged.files if isinstance(f, dict) and isinstance(f.get("path"), str)}
    if set(want) != set(target.pages) or len(want) != len(staged.files):
        raise Refusal("nogon-staging-mismatch", "the staged files are not the enrolled pages")
    root = Path(staged.root)
    seen = set()
    for dirpath, dirs, names in os.walk(root, followlinks=False):
        for n in dirs + names:
            if os.path.islink(os.path.join(dirpath, n)):
                raise Refusal("nogon-staging-mismatch", "the staging holds a symlink")
        for n in names:
            seen.add(os.path.relpath(os.path.join(dirpath, n), root).replace(os.sep, "/"))
    if seen != set(want):
        raise Refusal("nogon-staging-mismatch", "the staging holds files other than the enrolled pages")
    for rel, f in want.items():
        p = root / rel
        data = p.read_bytes()
        if (
            not stat.S_ISREG(os.lstat(p).st_mode)
            or len(data) != f.get("bytes")
            or hashlib.sha256(data).hexdigest() != f.get("sha256")
        ):
            raise Refusal("nogon-staging-mismatch", "a staged page does not match the gate's record")


def take_lock() -> int:
    d = paths.plugin_state_dir("nogon")
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(d, 0o700)
    fd = os.open(d / "sync.lock", os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        raise Refusal("nogon-locked", "another `prj nogon sync --write` is running; refusing") from None
    return fd


def receiver_check(target: Target, cfg: Config) -> None:
    """Read-only preflight through the root-owned receiver on the Nogon host: it must answer literal OK."""
    r = runner().run(
        ["ssh", *SSH_OPTS, "--", target.host, cfg.machine.receiver, "check", target.slug, target.label],
        timeout=CHECK_TIMEOUT,
    )
    if r.reason:
        raise Refusal("nogon-remote-refused", f"the remote check could not run ({r.reason})")
    if r.rc != 0 or r.out.strip() != "OK":
        tail = (r.err.strip().splitlines() or [f"ssh exit {r.rc}"])[-1]
        why = tail[4:] if tail.startswith("BAD:") else tail
        why = why if SAFE_CODE.fullmatch(why) else f"ssh exit {r.rc}"
        raise Refusal(
            "nogon-remote-refused",
            f"remote {target.remote} refused ({why})",
            hint=f"needs {cfg.machine.receiver} installed and /srv/<label> provisioned on {target.host}",
        )


def transfer(target: Target, cfg: Config, staged: Staged) -> Result:
    # --checksum without -t: unchanged pages are skipped and mtimes are not synced. The --rsync-path is plain
    # space-separated words (openrsync re-joins it): helper, mode, slug, label.
    return runner().run(
        [
            "rsync",
            "-r",
            "--checksum",
            "--delete",
            "--rsync-path",
            f"{cfg.machine.receiver} receive {target.slug} {target.label}",
            "-e",
            "ssh " + " ".join(SSH_OPTS),
            staged.root.rstrip("/") + "/",
            f"{target.host}:{target.remote}/",
        ],
        timeout=RSYNC_TIMEOUT,
    )


WARNING = (
    "--write mirrors exactly these pages and DELETES any other file under the remote destination; "
    "an offline plan cannot list those remote deletions"
)


def execute(ctx, cfg: Config, write: bool) -> tuple[dict, int, list[str]]:
    """(report, exit code, stderr lines). Raises Refusal for every failure before a transfer started."""
    target = resolve(ctx, cfg)
    lock = take_lock() if write else None
    tmp = None
    try:
        tmp = tempfile.mkdtemp(prefix="prj-nogon-")
        staged = run_gate(target, cfg, os.path.join(tmp, "staging"))
        report = {
            "mode": "write" if write else "plan",
            "team": target.team,
            "wiki": target.wiki,
            "receiver_slug": target.slug,
            "label": target.label,
            "host": target.host,
            "destination": target.remote + "/",
            "pages": len(staged.files),
            "bytes": staged.bytes,
            "files": [{"path": f["path"], "bytes": f["bytes"]} for f in staged.files],
            "gate": "passed",
            "staging": "local private temp directory, discarded after this command",
            "remote_calls": False,
            "warning": WARNING,
        }
        if not write:
            return report, 0, []
        receiver_check(target, cfg)
        report["receiver_check"] = "OK"
        report["remote_calls"] = True
        verify_staging(staged, target)  # the bytes about to leave are still the inspected bytes
        r = transfer(target, cfg, staged)
        if r.rc != 0:
            why = r.reason or f"exit {r.rc}"
            report["transfer"] = "failed"
            report["partial"] = True
            return (
                report,
                1,
                [
                    f"rsync failed ({why}); the remote {target.remote}/ may be partially updated",
                    "re-run `prj nogon sync --write` once the cause is fixed",
                ],
            )
        report["transfer"] = "ok"
        return report, 0, []
    finally:
        if tmp is not None:
            shutil.rmtree(tmp, ignore_errors=True)
        if lock is not None:
            os.close(lock)
