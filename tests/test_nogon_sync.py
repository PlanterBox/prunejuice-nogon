"""`prj nogon sync`: plan vs write, the gate, preflight, staging, locks and failure reporting (offline)."""

from __future__ import annotations

import json
import subprocess
import sys

import pytest

from conftest import FAKE_SECRET
from prunejuice_nogon import gate, sync
from prunejuice_nogon.transport import Result

ARGS = ["nogon", "sync", "--team", "alpha"]


def test_plan_makes_no_remote_call_and_leaves_no_state(site):
    rc, out, err = site.prj(*ARGS)
    assert rc == 0, err
    assert site.runner.kinds() == ["gate"]  # the local gate only: no ssh, no rsync
    assert "2 page(s)" in out and "entities/a.md" in out and "concepts/b.md" in out
    assert "nogon.example.test:/srv/alpha-l/wiki/" in out and "label alpha-l" in out
    assert "DELETES" in out and "plan only" in out
    assert not (site.tmp / "state").exists()  # no lock, no state for a plan


def test_plan_json_reports_counts_bytes_and_destination(site):
    rc, out, _ = site.prj(*ARGS, "--json")
    r = json.loads(out)
    assert rc == 0 and r["mode"] == "plan" and r["gate"] == "passed" and r["remote_calls"] is False
    assert r["pages"] == 2 and r["bytes"] == len("# A\nhello alpha\n") + len("# B\nbeta\n")
    assert (r["team"], r["wiki"], r["receiver_slug"], r["label"], r["host"]) == (
        "alpha",
        "wa",
        "alpha-slug",
        "alpha-l",
        "nogon.example.test",
    )
    assert r["destination"] == "/srv/alpha-l/wiki/"


def test_staging_is_discarded_after_plan_and_write(site):
    site.prj(*ARGS)
    site.prj(*ARGS, "--write")
    staged = [json.loads(c["input"])["staging"] for c in site.runner.calls if c["kind"] == "gate"]
    import os

    assert staged and not any(os.path.exists(s) for s in staged)


def test_write_preflights_before_rsync_and_transfers_exact_argv(site):
    rc, out, err = site.prj(*ARGS, "--write")
    assert rc == 0, err
    assert site.runner.kinds() == ["gate", "ssh", "rsync"]
    ssh = site.runner.calls[1]["argv"]
    assert ssh[:5] == ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10"]
    assert ssh[5:] == [
        "--",
        "nogon.example.test",
        "/usr/local/libexec/workon-nogon-receive",
        "check",
        "alpha-slug",
        "alpha-l",
    ]
    rs = site.runner.calls[2]["argv"]
    assert "--delete" in rs and "--checksum" in rs and "-t" not in rs and "-rt" not in rs
    assert rs[-1] == "nogon.example.test:/srv/alpha-l/wiki/"
    assert (
        rs[rs.index("--rsync-path") + 1]
        == "/usr/local/libexec/workon-nogon-receive receive alpha-slug alpha-l"
    )
    assert site.runner.transfers == [
        {"entities/a.md": b"# A\nhello alpha\n", "concepts/b.md": b"# B\nbeta\n"}
    ]
    assert "transferred" in out


def test_transfer_uses_inspected_bytes_even_if_source_changes(site):
    page = site.wikis["alpha"] / "entities" / "a.md"
    site.runner.on_ssh = lambda: page.write_text("# A\nCHANGED AFTER THE GATE\n")
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 0, err
    assert site.runner.transfers[0]["entities/a.md"] == b"# A\nhello alpha\n"
    assert page.read_text().endswith("CHANGED AFTER THE GATE\n")


def test_receiver_refusal_stops_the_transfer(site):
    site.runner.ssh_result = Result(1, "", "BAD:marker-mismatch\n")
    rc, out, err = site.prj(*ARGS, "--write")
    assert rc == 4
    assert site.runner.kinds() == ["gate", "ssh"]
    assert "marker-mismatch" in err and "transferred" not in out


def test_receiver_that_does_not_answer_ok_is_a_refusal(site):
    site.runner.ssh_result = Result(0, "NOPE\n")
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "rsync" not in site.runner.kinds()


def test_ssh_timeout_is_a_refusal_before_any_transfer(site):
    site.runner.ssh_result = Result(None, reason="timeout")
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "timeout" in err and "rsync" not in site.runner.kinds()


def test_rsync_timeout_reports_a_possibly_partial_remote(site):
    site.runner.rsync_result = Result(None, reason="timeout")
    rc, out, err = site.prj(*ARGS, "--write")
    assert rc == 1
    assert "partially updated" in err and "timeout" in err
    assert "transferred" not in out


def test_rsync_failure_reports_partial_state_in_json(site):
    site.runner.rsync_result = Result(23, "", "boom\n")
    rc, out, err = site.prj(*ARGS, "--write", "--json")
    r = json.loads(out)
    assert rc == 1 and r["partial"] is True and r["transfer"] == "failed" and r["ok"] is False
    assert "partially updated" in err


def test_second_writer_is_locked_out(site):
    fd = sync.take_lock()
    try:
        rc, _, err = site.prj(*ARGS, "--write")
    finally:
        import os

        os.close(fd)
    assert rc == 4 and "another" in err
    assert site.runner.calls == []


def test_gate_refusal_makes_zero_transport_calls_and_never_echoes_secrets(site):
    (site.wikis["alpha"] / "entities" / "a.md").write_text(f"token {FAKE_SECRET}\n")
    for extra, want in (([], 1), (["--write"], 4)):
        site.runner.calls.clear()
        rc, out, err = site.prj(*ARGS, *extra)
        assert rc == want
        assert "REFUSED" in err and "secret:slack-token" in err
        assert FAKE_SECRET not in out + err
        assert site.runner.kinds() == ["gate"]  # nothing remote, nothing after the refusal


def test_secret_shaped_page_name_is_never_echoed_or_transferred(site):
    name = f"entities/{FAKE_SECRET}.md"
    site.write_config(
        f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n'
        f'[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["{name}"]\n'
    )
    for extra in ([], ["--write"]):
        rc, out, err = site.prj(*ARGS, *extra, "--json")
        assert rc != 0
        assert FAKE_SECRET not in out + err
        assert "entry[0]" in err
    assert not site.runner.remote()


@pytest.mark.parametrize(
    "page", ["raw/r.md", "../x.md", "entities/../raw/r.md", "/etc/passwd", "entities/.h.md", "entities/a.txt"]
)
def test_disallowed_paths_are_refused_before_the_gate_runs(site, page):
    site.write_config(
        f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["{page}"]\n'
    )
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "nogon-pages-invalid" in err
    assert site.runner.calls == []


def test_symlink_escape_and_w01_unconfigured_fail_closed(site, tmp_path):
    (tmp_path / "outside.md").write_text("x\n")
    (site.wikis["alpha"] / "entities" / "l.md").symlink_to(tmp_path / "outside.md")
    site.write_config(
        f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n'
        '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/l.md"]\n'
    )
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "symlink" in err and site.runner.kinds() == ["gate"]
    site.write_config()
    site.core.w01_roots = []
    site.runner.calls.clear()
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "w01-gate-unconfigured" in err and site.runner.kinds() == ["gate"]


def test_content_deny_rule_and_work_vault_terms_are_refused(site):
    page = site.wikis["alpha"] / "entities" / "a.md"
    for text, code in (("DENYWORD here\n", "deny-rule-1"), ("W01ONLY here\n", "w01-token")):
        page.write_text(text)
        rc, out, err = site.prj(*ARGS)
        assert rc == 1 and code in err and "DENYWORD" not in out + err.replace("deny-rule", "")


def test_symlinked_wiki_root_is_refused(site, tmp_path):
    real = tmp_path / "realwiki"
    site.wikis["alpha"].rename(real)
    site.wikis["alpha"].symlink_to(real)
    rc, _, err = site.prj(*ARGS)
    assert rc == 1 and "symlink" in err and site.runner.calls == []


def test_unenrolled_and_reserved_destinations_are_refused_from_the_config(site):
    rc, _, err = site.prj("nogon", "sync", "--team", "charlie")
    assert rc == 2 and "not enabled" in err  # charlie lists no plugin: the client boundary (core)
    site.write_config(f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n')
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "nogon-not-enrolled" in err
    for label in ("home", "work"):
        site.write_config(
            f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n'
            f'[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "{label}"\npages = ["entities/a.md"]\n'
        )
        rc, _, err = site.prj(*ARGS, "--write")
        assert rc == 4 and "nogon-label-reserved" in err
    assert site.runner.calls == []


@pytest.mark.parametrize(
    "dest",
    [
        'host = "-oProxyCommand=x"\nlabel = "alpha-l"',
        'host = "a..b"\nlabel = "alpha-l"',
        'host = "https://u:p@h.test/"\nlabel = "alpha-l"',
        'host = "nogon.example.test"\nlabel = "../etc"',
        'host = "nogon.example.test"',
        'label = "alpha-l"',
    ],
)
def test_unsafe_or_missing_destination_in_the_config_is_invalid(site, dest):
    site.write_config(
        f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n'
        f'[teams.alpha.wikis.wa]\n{dest}\npages = ["entities/a.md"]\n'
    )
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc != 0 and "nogon-config-invalid" in err and site.runner.calls == []


def test_the_config_not_the_catalog_decides_where_sync_goes(site):
    site.write_catalog(
        alpha_props='nogon.label = "search-only-label"\nnogon.server = "elsewhere.example.test"\n'
    )
    rc, out, err = site.prj(*ARGS, "--json")
    r = json.loads(out)
    assert rc == 0 and (r["label"], r["host"]) == ("alpha-l", "nogon.example.test"), err
    site.write_catalog(alpha_props="")  # a team with no nogon properties can still mirror what it enrolled
    assert site.prj(*ARGS)[0] == 0


def test_sync_from_a_project_context_is_a_usage_error_with_a_hint(site):
    rc, _, err = site.prj("nogon", "sync", "--project", "pa")
    assert rc == 2 and "--team alpha" in err and site.runner.calls == []


def test_teams_are_isolated(site):
    site.prj("nogon", "sync", "--team", "bravo", "--write")
    paths = json.dumps(site.runner.calls)
    assert "bravo-l" in paths and "alpha" not in paths and "a.md" not in paths
    assert site.runner.transfers == [{"entities/z.md": b"# Z\nbravo only\n"}]
    site.runner.calls.clear()
    site.prj(*ARGS, "--write")
    assert "bravo" not in json.dumps(site.runner.calls) and "z.md" not in json.dumps(site.runner.calls)


def test_bad_config_is_reported_without_values(site):
    site.write_config("schema_version = 2\n")
    rc, _, err = site.prj(*ARGS)
    assert rc == 1 and "nogon-config-invalid" in err and site.runner.calls == []


def test_missing_wiki_tool_reports_instead_of_bypassing_the_gate(site, monkeypatch):
    site.write_config(
        'schema_version = 1\n[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/a.md"]\n'
    )
    monkeypatch.setenv("PATH", "/nonexistent")
    rc, _, err = site.prj(*ARGS)
    assert rc == 1 and "nogon-gate-unavailable" in err and site.runner.calls == []


def test_a_tampered_staging_is_refused_before_rsync(site):
    import os

    def tamper():
        staging = json.loads(site.runner.calls[0]["input"])["staging"]
        with open(os.path.join(staging, "entities", "a.md"), "ab") as f:
            f.write(b"x")

    site.runner.on_ssh = tamper
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and "nogon-staging-mismatch" in err and "rsync" not in site.runner.kinds()


# --- the standalone gate script -------------------------------------------------


def test_gate_script_without_the_wiki_package_says_unavailable():
    r = subprocess.run(
        [sys.executable, "-I", gate.__file__],
        input=json.dumps({"wiki": "/x", "pages": [], "staging": "/y"}),
        capture_output=True,
        text=True,
    )
    assert json.loads(r.stdout)["problems"] == [{"path": "", "code": "gate-unavailable"}]


def test_gate_refuses_oversize_duplicates_and_unmarked_wikis(tmp_path, site):
    wiki = site.wikis["alpha"]
    (wiki / "entities" / "big.md").write_bytes(b"x" * 1_000_001)
    req = {
        "wiki": str(wiki),
        "pages": ["entities/big.md", "entities/a.md", "entities/a.md"],
        "staging": str(tmp_path / "st"),
    }
    res = gate.run(req, site.core)
    codes = {(p["path"], p["code"]) for p in res["problems"]}
    assert ("entities/big.md", "too-large") in codes and ("entities/a.md", "duplicate-path") in codes
    assert res["ok"] is False and res["files"] == [] and not (tmp_path / "st").exists()
    (wiki / "SCHEMA.md").write_text("# no frontmatter\n")
    res = gate.run({**req, "pages": ["entities/a.md"]}, site.core)
    assert res["problems"] == [{"path": "", "code": "wiki-marker-missing"}]


# --- review fixes -----------------------------------------------------------------


def _two_teams_one_destination(site, bravo_slug, bravo_label):
    """bravo's enrollment (in nogon.toml, the authority) claims alpha's host + label and/or alpha's slug."""
    site.write_config(
        f'schema_version = 1\n[machine]\nwiki_python = "{sys.executable}"\n'
        '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\nslug = "alpha-slug"\n'
        'pages = ["entities/a.md", "concepts/b.md"]\n'
        f'[teams.bravo.wikis.wb]\nhost = "https://nogon.example.test:4433"\nlabel = "{bravo_label}"\n'
        f'slug = "{bravo_slug}"\npages = ["entities/z.md"]\n'
    )


@pytest.mark.parametrize("extra", [[], ["--write"]])
@pytest.mark.parametrize("scenario", ["same-destination", "same-slug"])
def test_two_teams_cannot_own_one_destination(site, extra, scenario):
    from prunejuice_nogon import sync as sync_mod

    assert not hasattr(sync_mod, "load_snapshot")  # no catalog read in the collision check
    if scenario == "same-destination":
        _two_teams_one_destination(site, bravo_slug="other-slug", bravo_label="alpha-l")
    else:
        _two_teams_one_destination(site, bravo_slug="alpha-slug", bravo_label="bravo-l")
    for team in ("alpha", "bravo"):
        site.runner.calls.clear()
        rc, out, err = site.prj("nogon", "sync", "--team", team, *extra, "--json")
        assert rc in (1, 4) and "nogon-destination-conflict" in err, (team, rc, err)
        assert site.runner.calls == []  # before staging and before any transport
        assert "z.md" not in out + err and "a.md" not in out + err
        assert team != "alpha" or "bravo" not in out + err  # the other enrollment is not named


@pytest.mark.parametrize("rc", [1, 2, None])
def test_gate_exit_status_must_be_zero(site, rc):
    inner = site.runner.run

    def run(argv, **kw):
        res = inner(argv, **kw)
        if len(argv) > 2 and argv[1] == "-I":
            return Result(rc, res.out, "boom", reason="" if rc is not None else "os-error")
        return res

    site.runner.run = run
    for extra, want in (([], 1), (["--write"], 4)):
        site.runner.calls.clear()
        r, _, err = site.prj(*ARGS, *extra)
        assert r == want and "nogon-gate-unavailable" in err
        assert site.runner.kinds() == ["gate"]  # no ssh, no rsync


@pytest.mark.parametrize(
    "doc", ['{"ok": true}', '{"ok": true, "files": "x"}', '{"ok": 1, "files": []}', "[]"]
)
def test_gate_success_document_must_be_valid(site, doc):
    inner = site.runner.run

    def run(argv, **kw):
        res = inner(argv, **kw)
        return Result(0, doc) if len(argv) > 2 and argv[1] == "-I" else res

    site.runner.run = run
    rc, _, err = site.prj(*ARGS, "--write")
    assert rc == 4 and site.runner.kinds() == ["gate"]
