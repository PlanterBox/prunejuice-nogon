"""The one seam for every external call of the plugin (gate, ssh, rsync, the search helper).

Tests replace `RUNNER` with a fake, so nothing here is reached offline. Nothing raises: every failure comes
back as a `Result` whose `reason` says what happened ("timeout", "not-found", "os-error").
"""

from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class Result:
    rc: int | None  # None: the program did not run to completion
    out: str = ""
    err: str = ""
    reason: str = ""  # "", "timeout", "not-found", "os-error"

    @property
    def ok(self) -> bool:
        return self.rc == 0


class Runner:
    def run(
        self,
        argv: Sequence[str],
        *,
        timeout: float,
        input: str | None = None,
        env: Mapping[str, str] | None = None,
        drop: Iterable[str] = (),
    ) -> Result:
        """Run `argv` (a bare name goes through PATH) with `input` on stdin, or stdin closed."""
        try:
            if not argv or not argv[0]:
                return Result(None, reason="not-found")
            exe = argv[0] if os.path.isabs(argv[0]) else shutil.which(argv[0])
            if not exe:
                return Result(None, reason="not-found")
            gone = set(drop)
            child = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k not in gone}
            child.update(env or {})
            r = subprocess.run(
                [exe, *argv[1:]],
                capture_output=True,
                timeout=timeout,
                input=None if input is None else input.encode(),
                stdin=subprocess.DEVNULL if input is None else None,
                env=child,
            )
            return Result(
                r.returncode,
                r.stdout.decode("utf-8", errors="replace"),
                r.stderr.decode("utf-8", errors="replace"),
            )
        except subprocess.TimeoutExpired:
            return Result(None, reason="timeout")
        except OSError:
            return Result(None, reason="os-error")


RUNNER: Runner = Runner()


def runner() -> Runner:
    return RUNNER
