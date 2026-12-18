"""Properties, the AGENTS.md section, status, validation, the client boundary, import-workon, plugins --json."""

from __future__ import annotations

import json
import socket
import sys

import pytest

import prunejuice_nogon
from prunejuice.catalog.load import load_snapshot
from prunejuice.plugins.ctx import plugin_context
from prunejuice.plugins.testing import assert_static
from prunejuice_nogon import grammar
from prunejuice_nogon.transport import Result


def ctx_for(site, team, kind="home"):
    cat = load_snapshot(site.catalog).catalog
    root = cat.teams[team].homes[0]
    return plugin_context(cat, team, kind=kind, root=root, catalog_path=str(site.catalog))


# --- properties and the section -------------------------------------------------


def test_property_specs():
    specs = {s.key: s for s in prunejuice_nogon.property_keys()}
    assert set(specs) == {"nogon.label", "nogon.alias", "nogon.server", "nogon.boundary"}
    assert all(s.scope == "team" and not s.list for s in specs.values())
    assert specs["nogon.label"].check("globex") is None and specs["nogon.label"].check("a b")
    assert (
        specs["nogon.label"].check("..")
        and specs["nogon.label"].check("-x")
        and specs["nogon.label"].check(3)
    )
    assert specs["nogon.alias"].check("!globex") is None and specs["nogon.alias"].check("globex")
    for ok in ("nogon.example.test", "https://nogon.example.test:4433", "http://h.test/"):
        assert specs["nogon.server"].check(ok) is None
    for bad in (
        "",
        "ssh://h.test",
        "https://u:p@h.test",
        "https://h.test/x",
        "-oProxyCommand=x",
        "h .test",
        "a..b",
        "https://h:99999",
    ):
        assert specs["nogon.server"].check(bad), bad
    assert grammar.server_host("HTTPS://X.Test:4433/".replace("HTTPS", "https")) == "x.test"


def test_section_is_static_shows_label_alias_and_example(site):
    s = assert_static(prunejuice_nogon, ctx_for(site, "alpha"))
    assert s.title == "Nogon"
    assert "`alpha-l`" in s.body and "`!al`" in s.body
    assert "prj nogon search --team alpha '<terms>'" in s.body
    assert "shared" in s.body and "untrusted" in s.body
    assert "a.md" not in s.body and "nogon.example" not in s.body  # no enrollment, host or page names
    assert assert_static(prunejuice_nogon, ctx_for(site, "bravo")).body.count("`!") == 0


def test_no_section_without_a_label(site):
    site.write_catalog(alpha_props="")
    assert prunejuice_nogon.agents_md_section(ctx_for(site, "alpha")) is None


# --- the client boundary --------------------------------------------------------


def test_unlisted_team_gets_no_section_no_findings_and_exit_2(site, monkeypatch):
    seen = []
    real = prunejuice_nogon.validate_team
    from prunejuice.plugins import hookimpl

    monkeypatch.setattr(
        prunejuice_nogon, "validate_team", hookimpl(lambda ctx: seen.append(ctx.team) or real(ctx))
    )
    from prunejuice import plugins

    plugins.reset()
    rc, out, err = site.prj("validate", "--json")
    assert "charlie" not in seen and set(seen) <= {"alpha", "bravo"} and seen
    assert not [f for f in json.loads(out) if f["subject"] == "charlie" and f["code"].startswith("nogon-")]
    for action in ("status", "search", "sync"):
        extra = ["x"] if action == "search" else []
        rc, _, err = site.prj("nogon", action, "--team", "charlie", *extra)
        assert rc == 2 and "not enabled" in err
    assert not site.runner.remote()  # validate's machine check may ask `rsync --version`; nothing remote
    from prunejuice.plugins.runtime import Provider

    cat = load_snapshot(site.catalog).catalog
    sections = Provider(cat, str(site.catalog))("charlie", cat.teams["charlie"].homes[0])
    assert sections.rendered == ()


def test_home_sync_renders_the_section_only_for_listed_teams(site):
    rc, out, err = site.prj("home", "sync", "--write")
    assert rc == 0, err
    alpha = (site.tmp / "homes" / "alpha" / "AGENTS.md").read_text()
    assert "## Nogon" in alpha and "`alpha-l`" in alpha
    assert "Nogon" not in (site.tmp / "homes" / "charlie" / "AGENTS.md").read_text()
    assert "alpha-l" not in (site.tmp / "homes" / "bravo" / "AGENTS.md").read_text()


# --- status ---------------------------------------------------------------------


def test_status_is_offline_and_never_calls_anything(site, monkeypatch):
    def blocked(*a, **k):
        raise AssertionError("status must not use the network")

    monkeypatch.setattr(socket, "socket", blocked)
    rc, out, err = site.prj("nogon", "status", "--team", "alpha", "--json")
    s = json.loads(out)
    assert rc == 0 and site.runner.calls == []
    assert s["label"] == "alpha-l" and s["alias"] == "!al" and s["server"] == "nogon.example.test"
    assert s["account"] == "shared" and s["remote"] == "unchecked"
    assert s["enrollment"] == [
        {
            "wiki": "wa",
            "receiver_slug": "alpha-slug",
            "host": "nogon.example.test",
            "label": "alpha-l",
            "pages": 2,
        }
    ]
    assert s["tools"]["search_helper"] == {"configured": True, "available": True}
    rc, out, _ = site.prj("nogon", "status", "--project", "pa")
    assert rc == 0 and "remote: unchecked" in out and "wiki wa, 2 page(s)" in out


# --- validation -----------------------------------------------------------------


def codes(site):
    rc, out, _ = site.prj("validate", "--json")
    return sorted((f["subject"], f["code"]) for f in json.loads(out) if f["code"].startswith("nogon-"))


def test_validate_team_is_clean_for_a_healthy_enrollment_and_a_search_only_team(site):
    assert codes(site) == [("nogon", "nogon-wiki-missing")] or codes(site) == []
    site.write_config(f'schema_version = 1\n[machine]\nsearch_helper = "{site.helper}"\n')
    assert codes(site) == []  # search-only: no enrollment is normal


@pytest.mark.parametrize(
    "cfg, code",
    [
        (
            '[teams.alpha.wikis.nope]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/a.md"]\n',
            "nogon-wiki-unknown",
        ),
        (
            '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = []\n',
            "nogon-pages-invalid",
        ),
        (
            '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["raw/r.md"]\n',
            "nogon-pages-invalid",
        ),
        (
            '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/a.md", "entities/a.md"]\n',
            "nogon-pages-invalid",
        ),
    ],
)
def test_validate_team_enrollment_findings(site, cfg, code):
    site.write_config(
        f'schema_version = 1\n[machine]\nsearch_helper = "{site.helper}"\nwiki_python = "{sys.executable}"\n{cfg}'
    )
    assert ("alpha", code) in codes(site)


def test_validate_team_other_findings(site):
    site.write_catalog(alpha_props='nogon.label = "alpha-l"\nnogon.labels = ["a", "b"]\n')
    assert ("alpha", "nogon-legacy-key") in codes(site)
    site.write_config(
        f'schema_version = 1\n[machine]\nsearch_helper = "{site.helper}"\n'
        '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "home"\npages = ["entities/a.md"]\n'
    )
    assert ("alpha", "nogon-label-reserved") in codes(site)
    site.write_config()
    (site.wikis["alpha"] / "SCHEMA.md").write_text("# x\n")
    assert ("alpha", "nogon-wiki-unmarked") in codes(site)
    site.write_config("schema_version = 9\n")
    assert ("alpha", "nogon-config-invalid") in codes(site)


def test_destination_mismatch_is_a_warning_about_the_teams_own_enrollment(site):
    assert ("alpha", "nogon-destination-mismatch") not in codes(site)
    site.write_catalog(alpha_props='nogon.label = "other-l"\nnogon.server = "nogon.example.test"\n')
    assert ("alpha", "nogon-destination-mismatch") in codes(site)
    site.write_catalog(alpha_props='nogon.label = "alpha-l"\nnogon.server = "https://elsewhere.test:4433"\n')
    assert ("alpha", "nogon-destination-mismatch") in codes(site)
    site.write_catalog(alpha_props="")  # nothing to disagree with
    assert ("alpha", "nogon-destination-mismatch") not in codes(site)


def test_validate_machine_is_local_only(site):
    site.write_config(
        'schema_version = 1\n[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/a.md"]\n'
    )
    got = {c for s, c in codes(site) if s == "nogon"}
    assert "nogon-helper-missing" in got
    site.write_config(
        f'schema_version = 1\n[machine]\nsearch_helper = "{site.helper}"\nwiki_python = "{sys.executable}"\n'
        '[teams.alpha.wikis.wa]\nhost = "nogon.example.test"\nlabel = "alpha-l"\npages = ["entities/a.md"]\n'
    )
    site.runner.version_result = Result(0, "rsync  version 3.3.0  protocol version 32\n")
    assert ("nogon", "nogon-rsync-incompatible") in codes(site)
    site.runner.version_result = Result(0, "openrsync: protocol version 29\n")
    assert ("nogon", "nogon-rsync-incompatible") not in codes(site)
    assert {k for k in site.runner.kinds()} <= {"rsync-version"}


# --- import-workon --------------------------------------------------------------


def workon(tmp_path, projects):
    p = tmp_path / "nogon-wikis.json"
    p.write_text(json.dumps({"schema_version": 1, "projects": projects}))
    return str(p)


@pytest.fixture
def imp(site, tmp_path):
    """A catalog whose teams are named like workon's slugs, and a workon file with two of them."""
    t = tmp_path / "homes"
    site.catalog.write_text(
        f"""schema_version = 1
[teams.planterbox]
name = "P"
homes = ["{t}/alpha"]
[teams.planterbox.wikis.planterbox]
path = "{t}/alpha/wiki"
default = true
[teams.riverside-choir]
name = "C"
homes = ["{t}/bravo"]
[teams.riverside-choir.wikis.rc]
path = "{t}/bravo/wiki"
default = true
"""
    )
    site.write_config("schema_version = 1\n")
    src = workon(
        tmp_path,
        {
            "planterbox": {"pages": ["entities/a.md", "concepts/b.md"]},
            "riverside-choir": {"pages": ["entities/z.md"]},
            "other": {"pages": ["entities/q.md"]},
        },
    )
    return site, src


def test_import_plan_writes_nothing(imp):
    site, src = imp
    rc, out, err = site.prj("nogon", "import-workon", "--from", src, "--json")
    r = json.loads(out)
    assert rc == 0 and r["wrote"] is False
    by = {x["slug"]: x for x in r["rows"]}
    assert by["planterbox"]["status"] == "import" and by["planterbox"]["pages"] == 2
    assert (by["planterbox"]["team"], by["planterbox"]["wiki"]) == ("planterbox", "planterbox")
    assert (by["riverside-choir"]["team"], by["riverside-choir"]["wiki"]) == (
        "riverside-choir",
        "rc",
    )
    assert by["other"]["status"] == "skipped"
    assert "entities/a.md" not in out  # counts, not page names
    assert "slug = " not in (site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml").read_text()


def test_import_write_keeps_receiver_slugs_and_is_idempotent(imp):
    site, src = imp
    rc, out, err = site.prj("nogon", "import-workon", "--from", src, "--write")
    assert rc == 0, err
    from prunejuice_nogon.config import load

    cfg = load()
    got = {(e.team, e.wiki): (e.slug, e.host, e.label, e.pages) for e in cfg.enrollments}
    assert got == {  # host/label come from workon's projects.json (server override, else the default)
        ("planterbox", "planterbox"): (
            "planterbox",
            "nogon.example.test",
            "planterbox",
            ("entities/a.md", "concepts/b.md"),
        ),
        ("riverside-choir", "rc"): (
            "riverside-choir",
            "rc.example.test",
            "rc-label",
            ("entities/z.md",),
        ),
    }
    assert oct((site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml").stat().st_mode & 0o777) == "0o600"
    rc, out, _ = site.prj("nogon", "import-workon", "--from", src, "--write", "--json")
    assert rc == 0 and {r["status"] for r in json.loads(out)["rows"]} == {"unchanged", "skipped"}


def test_import_never_overwrites_a_different_enrollment_or_accepts_bad_pages(imp, tmp_path):
    site, src = imp
    site.prj("nogon", "import-workon", "--from", src, "--write")
    changed = workon(tmp_path, {"planterbox": {"pages": ["entities/other.md"]}})
    before = (site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml").read_text()
    rc, out, err = site.prj("nogon", "import-workon", "--from", changed, "--write")
    assert rc == 4 and "conflict" in out
    assert (site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml").read_text() == before
    bad = workon(tmp_path, {"planterbox": {"pages": ["raw/x.md"]}})
    site.write_config("schema_version = 1\n")
    rc, out, _ = site.prj("nogon", "import-workon", "--from", bad)
    assert rc == 1 and "refused" in out and "raw/x.md" not in out


def test_import_skips_slugs_whose_team_is_not_in_the_catalog(site, tmp_path):
    site.write_config("schema_version = 1\n")
    rc, out, _ = site.prj(
        "nogon", "import-workon", "--from", workon(tmp_path, {"planterbox": {"pages": ["entities/a.md"]}})
    )
    assert rc == 0 and "skipped" in out
    assert not (site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml").read_text().count("[teams")


# --- the installed entry point --------------------------------------------------


def test_installed_entry_point_lists_nogon_with_its_properties(site, tmp_path):
    import importlib.metadata
    import os

    from prunejuice import plugins

    with pytest.MonkeyPatch.context() as m:  # only this swap is undone; the shared isolation stays
        m.setattr(plugins, "_entry_points", lambda: list(importlib.metadata.entry_points(group="prunejuice")))
        m.delenv("PRJ_LOAD_PLUGINS", raising=False)
        plugins.reset()
        rc, out, err = site.prj("plugins", "--json")
        row = next(r for r in json.loads(out) if r["name"] == "nogon")
        assert row["distribution"] == "prunejuice-nogon" and row["status"] == "loaded"
        assert set(row["actions"]) == {"sync", "search", "status", "import-workon"}
        assert "property_keys" in row["hooks"]
        # `plugins --json` does not list PropSpecs; the plugin manager holds them
        assert sorted(plugins.manager().specs("nogon")) == [
            "nogon.alias",
            "nogon.boundary",
            "nogon.label",
            "nogon.server",
        ]
    plugins.reset()
    assert os.environ["PRJ_STATE_DIR"] == str(tmp_path / "state")  # the site fixture's
    assert os.environ["PRJ_DATA_DIR"] == str(tmp_path / "prj-data")  # the autouse isolation survived


def test_prop_set_uses_the_plugin_specs(site):
    rc, _, err = site.prj("prop", "set", "nogon.boundary", "acct-1", "--team", "alpha")
    assert rc == 0, err
    assert site.prj("prop", "set", "nogon.label", "bad label", "--team", "alpha")[0] == 0
    _, out, _ = site.prj("validate", "--json")
    assert any(
        f["code"] == "property-invalid" and f["subject"] == "alpha" for f in json.loads(out)
    )  # spec check


def test_import_refuses_two_slugs_mapped_to_one_target(imp, tmp_path):
    site, src = imp
    both = workon(
        tmp_path, {"planterbox": {"pages": ["entities/a.md"]}, "other": {"pages": ["entities/q.md"]}}
    )
    cfg = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
    before = cfg.read_text()
    for extra, want in (([], 1), (["--write"], 4)):
        rc, out, err = site.prj(
            "nogon", "import-workon", "--from", both, "--map", "other=planterbox/planterbox", *extra
        )
        assert rc == want and out.count("refused") == 2 and "same team/wiki" in out
        assert cfg.read_text() == before


def test_import_rechecks_conflicts_under_the_lock_before_replacing(imp, monkeypatch):
    import contextlib

    from prunejuice_nogon import importer

    site, src = imp
    real = importer.locked

    @contextlib.contextmanager
    def racing():
        with real():
            # another writer lands a different enrollment after the plan was made, before the write
            site.write_config(
                'schema_version = 1\n[teams.planterbox.wikis.planterbox]\nhost = "nogon.example.test"\nlabel = "planterbox"\nslug = "planterbox"\npages = ["entities/mine.md"]\n'
            )
            yield

    monkeypatch.setattr(importer, "locked", racing)
    cfg = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
    rc, out, err = site.prj("nogon", "import-workon", "--from", src, "--write")
    assert rc == 4 and "nogon-import-refused" in err
    assert "mine.md" in cfg.read_text() and "riverside" not in cfg.read_text()


def test_import_lock_is_shared_by_every_writer_of_the_config_file(imp, monkeypatch, tmp_path):
    """Two imports with one XDG_CONFIG_HOME but different state dirs must still exclude each other."""
    import fcntl
    import os

    from prunejuice_nogon import importer

    site, src = imp
    lock_path = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # another importer, with its own state dir, holds it
    try:
        monkeypatch.setenv("PRJ_STATE_DIR", str(tmp_path / "another-state"))
        cfg = lock_path.with_name("nogon.toml")
        before = cfg.read_text()
        rc, out, err = site.prj("nogon", "import-workon", "--from", src, "--write")
        assert rc != 0 and "another" in err and cfg.read_text() == before
        assert not (tmp_path / "another-state").exists()  # the lock never lived in the state dir
    finally:
        os.close(fd)
    assert importer.lock_path() == lock_path


def test_import_refuses_a_slug_whose_host_or_label_cannot_be_resolved(imp):
    site, src = imp
    site.projects.write_text(
        json.dumps(
            {"projects": {"planterbox": {"nogon": {"server": "x.example.test"}}, "riverside-choir": {}}}
        )
    )
    cfg = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
    for extra, want in (([], 1), (["--write"], 4)):
        rc, out, err = site.prj("nogon", "import-workon", "--from", src, *extra)
        assert rc == want and out.count("refused") == 2 and "no host/label" in out
        assert cfg.read_text() == "schema_version = 1\n"


def test_import_refuses_destinations_claimed_twice(imp, tmp_path):
    site, src = imp
    site.projects.write_text(
        json.dumps(
            {
                "defaults": {"nogon": {"server": "https://nogon.example.test"}},
                "projects": {
                    "planterbox": {"nogon": {"label": "same"}},
                    "riverside-choir": {"nogon": {"label": "same"}},
                },
            }
        )
    )
    rc, out, _ = site.prj("nogon", "import-workon", "--from", src, "--write")
    assert rc == 4 and out.count("owned twice") == 2


@pytest.mark.parametrize(
    "host, label, slug",
    [
        ("elsewhere.example.test", "elsewhere", "planterbox"),  # reused receiver slug, different destination
        ("nogon.example.test", "planterbox", "legacy-slug"),  # reused host + label, different slug
    ],
)
def test_import_applies_the_sync_ownership_rule(imp, host, label, slug):
    """Existing enrollment of another team owns the slug or the destination: the import must refuse, as sync would."""
    site, src = imp
    cfg = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
    site.write_config(
        "schema_version = 1\n[teams.legacy.wikis.lw]\n"
        f'host = "{host}"\nlabel = "{label}"\nslug = "{slug}"\npages = ["entities/l.md"]\n'
    )
    before = cfg.read_bytes()
    for extra, want in (([], 1), (["--write"], 4)):
        rc, out, err = site.prj("nogon", "import-workon", "--from", src, *extra)
        assert rc == want and "refused" in out and "ownership" in out
        assert cfg.read_bytes() == before


def test_import_rechecks_ownership_under_the_lock(imp, monkeypatch):
    import contextlib

    from prunejuice_nogon import importer

    site, src = imp
    cfg = site.tmp / "xdg" / "prunejuice" / "plugins" / "nogon.toml"
    real = importer.locked

    @contextlib.contextmanager
    def racing():
        with real():  # another writer claims the slug between the plan and the write
            site.write_config(
                'schema_version = 1\n[teams.legacy.wikis.lw]\nhost = "x.example.test"\nlabel = "x"\n'
                'slug = "planterbox"\npages = ["entities/l.md"]\n'
            )
            yield

    monkeypatch.setattr(importer, "locked", racing)
    rc, _, err = site.prj("nogon", "import-workon", "--from", src, "--write")
    assert rc == 4 and "riverside" not in cfg.read_text()
