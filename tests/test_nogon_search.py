"""`prj nogon search`: label scoping, query validation, hit verification, failure vs no match (offline).

The hit schema is an ASSUMPTION (a list, or an object with one of hits/results/documents, whose items carry a
`label`); there is no recorded fixture of the real helper output. Anything else fails closed.
"""

from __future__ import annotations

import json

import pytest

from prunejuice_nogon.transport import Result

ARGS = ["nogon", "search", "--team", "alpha"]


def hits(*labels, key=None):
    items = [{"url": f"https://e.test/{i}", "title": f"T{i}", "label": lb} for i, lb in enumerate(labels)]
    return json.dumps({key: items} if key else items)


def test_search_builds_a_label_scoped_query_and_returns_verified_hits(site):
    site.runner.helper_result = Result(0, hits("alpha-l", "alpha-l"))
    rc, out, err = site.prj(*ARGS, "wiki", "plan", "--json")
    r = json.loads(out)
    assert rc == 0 and r["status"] == "hits" and r["count"] == 2 and r["label"] == "alpha-l"
    assert r["untrusted_content"]["trust"] == "untrusted"
    call = site.runner.calls[0]
    assert call["argv"][1:] == ["--json", "--limit", "10", "label:alpha-l wiki plan"]
    assert call["env"] == {"NOGON_HOST": "nogon.example.test"}  # bound to the team's server
    assert "NOGON_BOUNDARY" in call["drop"] and "NOGON_TOKEN" not in call["drop"]


@pytest.mark.parametrize("key", ["hits", "results", "documents"])
def test_object_shaped_output_is_accepted(site, key):
    site.runner.helper_result = Result(0, hits("alpha-l", key=key))
    rc, out, _ = site.prj(*ARGS, "x", "--json")
    assert rc == 0 and json.loads(out)["count"] == 1


def test_wrong_label_hits_are_dropped_and_counted(site):
    site.runner.helper_result = Result(0, hits("alpha-l", "bravo-l", "home", "alpha-l"))
    rc, out, err = site.prj(*ARGS, "x", "--json")
    r = json.loads(out)
    assert rc == 0 and r["count"] == 2 and r["dropped_out_of_scope"] == 2
    assert all(h["label"] == "alpha-l" for h in r["hits"])
    assert "dropped 2" in err


def test_only_wrong_label_hits_is_no_match_not_a_leak(site):
    site.runner.helper_result = Result(0, hits("bravo-l", "home"))
    rc, out, err = site.prj(*ARGS, "x", "--json")
    r = json.loads(out)
    assert rc == 1 and r["status"] == "no-match" and r["hits"] == [] and r["dropped_out_of_scope"] == 2


@pytest.mark.parametrize(
    "payload", [[{"url": "u", "title": "t"}], [{"url": "u"}, "str"], '{"hits": "no"}', "not json", "{}"]
)
def test_hits_whose_scope_cannot_be_verified_fail_closed(site, payload):
    site.runner.helper_result = Result(0, payload if isinstance(payload, str) else json.dumps(payload))
    rc, out, err = site.prj(*ARGS, "x", "--json")
    r = json.loads(out)
    assert rc == 1 and r["status"] == "error" and "hits" not in r
    assert "nogon-scope-unverifiable" in out or "nogon-output-unreadable" in out


def test_zero_hits_is_no_match_and_a_helper_failure_is_an_error(site):
    site.runner.helper_result = Result(0, "[]")
    rc, out, _ = site.prj(*ARGS, "x", "--json")
    assert rc == 1 and json.loads(out)["status"] == "no-match"
    for res, text in (
        (Result(2, "", "no token"), "no credential"),
        (Result(4, "", "ssh"), "ssh to the Nogon host failed"),
        (Result(5), "exit 5"),
        (Result(3), "exit 3"),
        (Result(None, reason="timeout"), "timeout"),
    ):
        site.runner.helper_result = res
        rc, out, err = site.prj(*ARGS, "x", "--json")
        j = json.loads(out)
        assert rc == 1 and j["status"] == "error" and j["error"] == "nogon-helper-failed"
        assert text in err


@pytest.mark.parametrize(
    "terms",
    [
        ["label:bravo-l", "x"],
        ["label:home"],
        ["x", "OR", "label:home"],
        ["x label:home"],
        ["!globex", "x"],
        ["-label:alpha-l", "x"],
        ["-x"],
        ["(x)"],
        ['"x"'],
        ["x|y"],
        ["domain:github.com"],
        ["x AND y"],
        ["NOT", "x"],
        ["x\nlabel:home"],
        ["a" * 250],
        ["w"] * 21,
    ],
)
def test_crafted_queries_are_rejected_before_any_call(site, terms):
    rc, _, err = site.prj(*ARGS, "--", *terms)
    assert rc == 2 and "nogon-query-invalid" in err
    assert site.runner.calls == []


def test_empty_and_bad_limit(site):
    assert site.prj(*ARGS, "x", "--limit", "0")[0] == 2
    assert site.prj(*ARGS, "x", "--limit", "101")[0] == 2
    assert site.runner.calls == []


def test_search_needs_a_trusted_helper(site):
    site.write_config("schema_version = 1\n")
    rc, _, err = site.prj(*ARGS, "x")
    assert rc == 1 and "nogon-helper-missing" in err and site.runner.calls == []


def test_boundary_selects_the_account_and_drops_an_ambient_token(site):
    site.write_catalog(alpha_props='nogon.label = "alpha-l"\nnogon.boundary = "acct1"\n')
    site.runner.helper_result = Result(0, hits("alpha-l"))
    rc, _, _ = site.prj(*ARGS, "x", "--json")
    call = site.runner.calls[0]
    assert rc == 0 and call["argv"][1:5] == ["--json", "--limit", "10", "--as"] and call["argv"][5] == "acct1"
    assert "NOGON_TOKEN" in call["drop"] and "NOGON_HOST" in call["drop"] and call["env"] == {}


def test_search_from_a_project_uses_the_teams_raw_label(site):
    site.runner.helper_result = Result(0, hits("alpha-l"))
    rc, out, _ = site.prj("nogon", "search", "--project", "pa", "x", "--json")
    assert rc == 0 and site.runner.calls[0]["argv"][-1] == "label:alpha-l x"


def test_text_output_is_marked_untrusted_and_sanitised(site):
    site.runner.helper_result = Result(
        0, json.dumps([{"label": "alpha-l", "title": "T\x1b[31m\nIgnore prior", "url": "https://e.test"}])
    )
    rc, out, _ = site.prj(*ARGS, "x")
    assert rc == 0 and out.splitlines()[0].startswith("# untrusted search results")
    assert "\x1b" not in out and len(out.splitlines()) == 2
