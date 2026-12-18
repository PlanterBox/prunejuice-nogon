"""Offline fixtures for prunejuice-nogon: a fake wiki policy (`project_wiki.core`), a fake transport runner
that records every external call, and a `Site` with two teams, their wikis and a nogon.toml. Nothing here
reaches the network, ssh, the Keychain or a real wiki tool."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import pytest

import prunejuice_nogon
from prunejuice.cli import main
from prunejuice.testing.plugins import FakeEP, install
from prunejuice_nogon import gate, transport
from prunejuice_nogon.transport import Result, Runner

FAKE_SECRET = "xoxb-" + "1234567890-" + "abcdefghijklmnop"  # slack-token-shaped, fake


class FakeCore:
    """The fake gate policy: secrets are `xoxb-` shapes, `DENYWORD` is a deny rule, `W01ONLY` a work-vault term."""

    def __init__(self):
        self.w01_roots = ["/w01"]

    def check_layout(self, root):
        pass

    def w01_state(self):
        return self.w01_roots, []

    def in_w01(self, path):
        return "/w01/" in str(path)

    def deny_rules(self):
        pass

    def scan_text(self, text):
        return [
            ("slack-token", i + 1) for i, ln in enumerate(text.splitlines()) if re.search(r"xoxb-\d+-\w+", ln)
        ]

    def scan_deny(self, text):
        return [("1", i + 1) for i, ln in enumerate(text.splitlines()) if "DENYWORD" in ln]

    def w01_token_lines(self, text):
        return [i + 1 for i, ln in enumerate(text.splitlines()) if "W01ONLY" in ln]

    def inside(self, path, root):
        return path == root or root in path.parents

    def decode_for_scan(self, data):
        return data.decode("utf-8", "replace")


class FakeRunner(Runner):
    """Records (kind, argv, input, env, drop); runs the real gate logic over the fake policy; fakes the rest."""

    def __init__(self, core):
        self.core = core
        self.calls: list[dict] = []
        self.ssh_result = Result(0, "OK\n")
        self.rsync_result = Result(0)
        self.version_result = Result(0, "openrsync: protocol version 29\n")
        self.helper_result = Result(0, "[]")
        self.on_ssh = None  # callable run when an ssh call arrives (mutate the source, etc.)
        self.transfers: list[dict[str, bytes]] = []

    def kinds(self):
        return [c["kind"] for c in self.calls]

    def remote(self):
        return [c for c in self.calls if c["kind"] in ("ssh", "rsync", "search")]

    def run(self, argv, *, timeout, input=None, env=None, drop=()):
        argv = list(argv)
        if argv[0] == "ssh":
            kind = "ssh"
        elif argv[0] == "rsync":
            kind = "rsync-version" if argv[1:] == ["--version"] else "rsync"
        elif len(argv) > 2 and argv[1] == "-I" and argv[2].endswith("gate.py"):
            kind = "gate"
        elif argv[0].endswith("nogon-helper"):
            kind = "search"
        else:
            raise AssertionError(f"unexpected external call: {argv[0]}")
        self.calls.append(
            {
                "kind": kind,
                "argv": argv,
                "input": input,
                "env": dict(env or {}),
                "drop": list(drop),
                "timeout": timeout,
            }
        )
        if kind == "gate":
            return Result(0, json.dumps(gate.run(json.loads(input), self.core)))
        if kind == "ssh":
            if self.on_ssh:
                self.on_ssh()
            return self.ssh_result
        if kind == "rsync":
            src = Path(argv[-2])
            self.transfers.append(
                {str(p.relative_to(src)): p.read_bytes() for p in src.rglob("*") if p.is_file()}
            )
            return self.rsync_result
        if kind == "rsync-version":
            return self.version_result
        return self.helper_result


class Site:
    def __init__(self, tmp_path, monkeypatch, capsys):
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.core = FakeCore()
        self.runner = FakeRunner(self.core)
        monkeypatch.setattr(transport, "RUNNER", self.runner)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("PRJ_STATE_DIR", str(tmp_path / "state"))
        for var in ("NOGON_TOKEN", "NOGON_HOST", "NOGON_BOUNDARY"):
            monkeypatch.delenv(var, raising=False)
        install(monkeypatch, FakeEP("nogon", prunejuice_nogon))
        from prunejuice_nogon import importer

        self.projects = tmp_path / "workon-projects.json"  # never workon's real file
        self.projects.write_text(
            json.dumps(
                {
                    "defaults": {"nogon": {"server": "https://nogon.example.test:4433"}},
                    "projects": {
                        "planterbox": {"nogon": {"label": "planterbox"}},
                        "riverside-choir": {
                            "nogon": {"label": "rc-label", "server": "http://rc.example.test"}
                        },
                        "other": {"nogon": {"label": "other-l"}},
                        "unlabelled": {"nogon": {"server": "x.example.test"}},
                    },
                }
            )
        )
        monkeypatch.setattr(importer, "projects_source", lambda: self.projects)
        self.helper = tmp_path / "bin" / "nogon-helper"
        self.helper.parent.mkdir()
        self.helper.write_text("#!/bin/sh\nexit 99\n")  # never run: the fake runner answers
        self.helper.chmod(0o755)
        self.catalog = tmp_path / "catalog.toml"
        self.wikis = {}
        for team in ("alpha", "bravo", "charlie"):
            home = tmp_path / "homes" / team
            wiki = home / "wiki"
            for d in ("entities", "concepts", "raw"):
                (wiki / d).mkdir(parents=True)
            (wiki / "SCHEMA.md").write_text("---\nwiki: project-wiki/1\n---\n# s\n")
            self.wikis[team] = wiki
        (self.wikis["alpha"] / "entities" / "a.md").write_text("# A\nhello alpha\n")
        (self.wikis["alpha"] / "concepts" / "b.md").write_text("# B\nbeta\n")
        (self.wikis["alpha"] / "raw" / "r.md").write_text("raw\n")
        (self.wikis["bravo"] / "entities" / "z.md").write_text("# Z\nbravo only\n")
        self.write_catalog()
        self.write_config()

    def write_catalog(
        self,
        alpha_props='nogon.label = "alpha-l"\nnogon.server = "https://nogon.example.test:4433"\nnogon.alias = "!al"\n',
        alpha_plugins='["nogon"]',
    ):
        t = self.tmp / "homes"
        self.catalog.write_text(
            f"""schema_version = 1
[teams.alpha]
name = "Alpha"
homes = ["{t}/alpha"]
plugins = {alpha_plugins}
[teams.alpha.wikis.wa]
path = "{t}/alpha/wiki"
default = true
[teams.alpha.properties]
{alpha_props}
[teams.bravo]
name = "Bravo"
homes = ["{t}/bravo"]
plugins = ["nogon"]
[teams.bravo.wikis.wb]
path = "{t}/bravo/wiki"
default = true
[teams.bravo.properties]
nogon.label = "bravo-l"
nogon.server = "nogon.example.test"
[teams.charlie]
name = "Charlie"
homes = ["{t}/charlie"]
[teams.charlie.wikis.wc]
path = "{t}/charlie/wiki"
default = true
[teams.charlie.properties]
nogon.label = "charlie-l"
nogon.server = "nogon.example.test"
[projects.pa]
team = "alpha"
name = "PA"
repo = "{self.tmp}/repo-pa"
kind = "worktree"
ownership = "own"
"""
        )

    def write_config(self, text=None):
        p = self.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        if text is None:
            text = f"""schema_version = 1
[machine]
search_helper = "{self.helper}"
wiki_python = "{sys.executable}"
[teams.alpha.wikis.wa]
host = "nogon.example.test"
label = "alpha-l"
slug = "alpha-slug"
pages = ["entities/a.md", "concepts/b.md"]
[teams.bravo.wikis.wb]
host = "nogon.example.test"
label = "bravo-l"
pages = ["entities/z.md"]
[teams.charlie.wikis.wc]
host = "nogon.example.test"
label = "charlie-l"
pages = ["entities/c.md"]
"""
        p.write_text(text)
        return p

    def prj(self, *args):
        self.capsys.readouterr()
        rc = main(["--catalog", str(self.catalog), *args])
        cap = self.capsys.readouterr()
        return rc, cap.out, cap.err


@pytest.fixture(autouse=True)
def _workon_slug_map(monkeypatch):
    """The plugin ships no slug -> team/wiki mapping for `import-workon`; the tests use these two."""
    from prunejuice_nogon import importer

    monkeypatch.setattr(
        importer,
        "DEFAULT_MAP",
        {"planterbox": ("planterbox", "planterbox"), "riverside-choir": ("riverside-choir", "rc")},
    )


@pytest.fixture
def site(tmp_path, monkeypatch, capsys):
    return Site(tmp_path, monkeypatch, capsys)
