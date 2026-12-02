"""The project profile, phase 1: `.orch/project.toml` parsed and checked, its canonical hash,
approval (latest only), revocation, drift, what applies, the CLI, the MCP tools and the
cleanup with the project."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from test_notifications import lead
from typer.testing import CliRunner

from orchestrator import cli, mcp_server, profiles
from orchestrator.service import Orchestrator, OrchestratorError

PROFILE = """\
# the project profile
version = 1
summary = "Python web service. One PR per ticket."

[environment]
rules = ["AGENTS.md"]
mcp_servers = ["docs-db"]

[conventions]
branch = "feature/{ticket}-{slug}"
base = "main"

[roles.worker]
claude = "implementer"
codex = "implementer"
missing = "builtin"

[[sources]]
name = "tasks"
kind = "markdown-table"
path = "docs/tasks.md"
ref = "base"
poll = "5m"
[sources.select]
heading = "Tasks"
[sources.columns]
id = "Key"
title = "Title"
status = "State"
description = ["Notes"]
[sources.status_map]
todo = "ready"
done = "done"

[[sources]]
name = "tracker"
kind = "issue-tracker:example"
url = "https://tracker.example.com"
credential = "tracker-main"
[sources.select]
query = "project = PROJ"
[sources.status_map]
"To Do" = "ready"

[board]
precedence = ["tracker", "tasks"]
on_removed = "keep"
[board.states]
idea = "local"
ready = ["tasks", "tracker"]
"""

# The same profile, formatted otherwise: other comments, order, quoting and inline tables.
REFORMATTED = """\
summary = 'Python web service. One PR per ticket.'
version = 1   # schema

[board]
on_removed = "keep"
precedence = [ "tracker", "tasks" ]
states = { ready = ["tasks", "tracker"], idea = "local" }

[conventions]
base = "main"
branch = "feature/{ticket}-{slug}"

[environment]
mcp_servers = ["docs-db"]
rules = ["AGENTS.md"]

[roles]
worker = { missing = "builtin", codex = "implementer", claude = "implementer" }

[[sources]]
kind = "markdown-table"
name = "tasks"
path = "docs/tasks.md"
poll = "5m"
ref = "base"
select = { heading = "Tasks" }
columns = { title = "Title", id = "Key", status = "State", description = ["Notes"] }
status_map = { done = "done", todo = "ready" }

[[sources]]
name = "tracker"
kind = "issue-tracker:example"
url = "https://tracker.example.com"
credential = "tracker-main"
select = { query = "project = PROJ" }
status_map = { "To Do" = "ready" }
"""


def write(repo: Path, text: str) -> Path:
    path = repo / ".orch" / "project.toml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


# -- the parser and the checks ----------------------------------------------


def test_a_valid_profile_has_no_errors_and_no_unknown_keys() -> None:
    file = profiles.parse(PROFILE)
    assert file.errors == [] and file.unknown == []
    assert file.valid and file.data["roles"]["worker"]["claude"] == "implementer"
    assert "sources[0].columns.id" in file.known and "roles.worker" in file.known


def test_the_design_documents_example_is_valid() -> None:
    doc = (Path(__file__).parent.parent / "docs" / "project-environments-design.md").read_text()
    example = doc.split("```toml\n", 1)[1].split("```", 1)[0]
    file = profiles.parse(example)
    assert (file.errors, file.unknown) == ([], [])


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("summary = 'x'", "`version` is missing"),
        ("version = 2", "version: must be 1"),
        ("version = true", "version: must be 1"),
        ("version = 1\nsummary = '" + "s" * 601 + "'", "summary: is too long"),
        ("version = 1\nenvironment = 3", "environment: must be a table"),
        ("version = 1\n[environment]\nrules = ['../outside.md']", "relative path inside"),
        ("version = 1\n[environment]\nskills = '/abs'", "list of non-empty strings"),
        ("version = 1\n[roles.lead]\nclaude = 'boss'", "the lead role cannot be mapped"),
        ("version = 1\n[roles.worker]\nclaude = '../x'", "agent definition's name"),
        ("version = 1\n[roles.worker]\nmissing = 'maybe'", "builtin, portable, refuse"),
        ("version = 1\n[[sources]]\nname = 'a'\nkind = 'rss'", "unknown kind 'rss'"),
        ("version = 1\n[[sources]]\nname = 'a'\nkind = 'markdown-table'", "needs `columns`"),
        (
            "version = 1\n[[sources]]\nname = 'a'\nkind = 'issue-tracker:example'\nurl = 'http://x'",
            "https:// URL",
        ),
        (
            "version = 1\n[[sources]]\nname = 'a'\nkind = 'issue-tracker:example'\nurl = 'https://x'"
            "\npoll = '30s'",
            "at least 1m",
        ),
        (
            "version = 1\n[[sources]]\nname = 'a'\nkind = 'markdown-list'\npath = 'x.md'"
            "\npattern = '(unclosed'",
            "not a valid regular expression",
        ),
        (
            "version = 1\n[[sources]]\nname = 'a'\nkind = 'issue-tracker:example'\nurl = 'https://x'"
            "\n[sources.status_map]\nopen = 'someday'",
            "must be a board state",
        ),
        ("version = 1\n[board]\nprecedence = ['nowhere']", "names no source 'nowhere'"),
        ("version = 1\n[board]\non_removed = 'shred'", "keep, delete"),
        ("version = = 1", "invalid TOML"),
    ],
)
def test_an_invalid_profile_says_what_is_wrong(text: str, error: str) -> None:
    file = profiles.parse(text)
    assert not file.valid
    assert any(error in line for line in file.errors), file.errors


@pytest.mark.parametrize(
    "text",
    [
        "version = 1\nwhen = 2026-12-01T10:00:00Z",
        "version = 1\n[conventions]\nbase = 2026-12-01",
        "version = 1\n[[sources]]\nname = 'a'\nkind = 'issue-tracker:example'\nurl = 'https://x'"
        "\n[sources.select]\nsince = 10:00:00",
    ],
)
def test_toml_date_and_time_values_are_refused_anywhere(text: str) -> None:
    file = profiles.parse(text)
    assert any("date and time values are not allowed" in line for line in file.errors)


def test_unknown_keys_are_reported_not_fatal() -> None:
    text = PROFILE.replace("[conventions]", "future = 'x'\n[conventions]\ncolour = 'blue'")
    text += "\n[later]\nthing = 1\n"
    file = profiles.parse(text)
    assert file.valid
    assert file.unknown == ["conventions.colour", "environment.future", "later"]


def test_the_canonical_form_is_sorted_compact_utf8() -> None:
    assert profiles.canonical({"b": "é", "a": [1, {"d": 1, "c": 2}]}) == (
        '{"a":[1,{"c":2,"d":1}],"b":"é"}'.encode()
    )
    stamp = profiles.tomllib.loads("t = 2026-12-01")["t"]
    assert profiles.canonical({"t": stamp}) == b'{"t":{"$toml-datetime":"2026-12-01"}}'


def test_formatting_and_comments_do_not_change_the_hash() -> None:
    first, second = profiles.parse(PROFILE), profiles.parse(REFORMATTED)
    assert second.errors == []
    assert first.sha256 == second.sha256
    assert profiles.parse(PROFILE + "\n# one more comment\n").sha256 == first.sha256
    assert profiles.parse(PROFILE.replace("5m", "6m")).sha256 != first.sha256


def test_a_file_too_large_or_not_utf8_is_an_error(tmp_path: Path) -> None:
    path = write(tmp_path, "version = 1\n# " + "x" * profiles.MAX_BYTES)
    assert "too large" in profiles.read(tmp_path).errors[0]
    path.write_bytes(b"version = 1\nsummary = '\xff'\n")
    assert "not UTF-8" in profiles.read(tmp_path).errors[0]
    path.unlink()
    assert not profiles.read(tmp_path).exists


def test_a_byte_order_mark_is_accepted_and_not_hashed(tmp_path: Path) -> None:
    path = write(tmp_path, PROFILE)
    plain = profiles.read(tmp_path)
    path.write_bytes(b"\xef\xbb\xbf" + PROFILE.encode())
    marked = profiles.read(tmp_path)
    assert marked.errors == [] and marked.sha256 == plain.sha256


def test_the_size_limit_holds_at_the_boundary(tmp_path: Path) -> None:
    head = "version = 1\n# "
    write(tmp_path, head + "x" * (profiles.MAX_BYTES - len(head)))
    assert profiles.read(tmp_path).errors == []
    write(tmp_path, head + "x" * (profiles.MAX_BYTES - len(head) + 1))
    assert profiles.read(tmp_path).errors == [f"too large (more than {profiles.MAX_BYTES} bytes)"]


# Each of these exhausts the recursion of the parser (or of a walk over what it returns).
HOSTILE = {
    "nested arrays": "version = 1\nx = " + "[" * 5000 + "]" * 5000,
    "nested inline tables": "version = 1\nx = " + "{a = " * 5000 + "1" + "}" * 5000,
    "long dotted header": "version = 1\n[" + ".".join(["a"] * 5000) + "]\n",
}


@pytest.mark.parametrize("text", HOSTILE.values(), ids=HOSTILE.keys())
def test_deep_nesting_is_an_error_not_a_crash(text: str) -> None:
    file = profiles.parse(text)
    assert not file.valid and file.data is None
    assert "nested too deeply" in file.errors[0] or "cannot parse" in file.errors[0]


def test_nesting_past_the_limit_is_refused_before_it_is_walked() -> None:
    depth = profiles.MAX_DEPTH  # with the document's own table: one level more than allowed
    file = profiles.parse("version = 1\nx = " + "[" * depth + "]" * depth)
    assert file.errors == [f"nested too deeply (at most {profiles.MAX_DEPTH} levels)"]
    inside = profiles.parse("version = 1\nx = " + "[" * (depth - 1) + "]" * (depth - 1))
    assert inside.errors == [] and inside.unknown == ["x"]


# -- approval, revocation, drift and what applies ---------------------------


def test_states_from_none_to_approved(orch: Orchestrator, repo: Path, project: str) -> None:
    assert orch.profile_status(project).state == profiles.NONE
    assert orch.effective_profile(project) is None
    write(repo, PROFILE)
    status = orch.profile_status(project)
    assert (status.state, status.profile) == (profiles.UNAPPROVED, None)

    status = orch.approve_profile(project)

    assert (status.state, status.applies, status.drift) == (profiles.APPROVED, "file", None)
    assert orch.effective_profile(project) == json.loads(profiles.canonical(status.file.data))
    approval = profiles.latest(orch.store, project)
    assert approval.sha256 == status.file.sha256 and approval.text == PROFILE
    assert json.loads(approval.known_keys) == status.file.known
    pins = json.loads(approval.pins)  # nothing the profile names exists in this repository
    assert pins["entries"] == {} and pins["missing"] == [
        "agent:claude:implementer", "agent:codex:implementer", "mcp:docs-db",
    ]  # fmt: skip


def test_a_reformatted_file_stays_approved(orch: Orchestrator, repo: Path, project: str) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)
    write(repo, REFORMATTED)
    assert orch.profile_status(project).state == profiles.APPROVED


@pytest.mark.parametrize(
    ("change", "drift"),
    [
        (lambda path: path.write_text(PROFILE.replace("5m", "15m")), profiles.CHANGED),
        (lambda path: path.unlink(), profiles.MISSING_FILE),
        (lambda path: path.write_text(PROFILE + "\nversion = 2\n"), profiles.INVALID),
    ],
)
def test_drift_applies_the_approved_copy(
    orch: Orchestrator, repo: Path, project: str, change, drift: str
) -> None:
    path = write(repo, PROFILE)
    approved = orch.approve_profile(project).profile
    change(path)

    status = orch.profile_status(project)

    assert (status.state, status.drift, status.applies) == (profiles.DRIFT, drift, "approval")
    assert status.profile == approved
    assert orch.effective_profile(project)["sources"][0]["poll"] == "5m"


def test_only_the_latest_approval_counts(orch: Orchestrator, repo: Path, project: str) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)
    write(repo, PROFILE.replace("5m", "15m"))
    orch.approve_profile(project)
    write(repo, PROFILE)  # back to the text approved first: not revived

    status = orch.profile_status(project)

    assert (status.state, status.drift) == (profiles.DRIFT, profiles.CHANGED)
    assert status.profile["sources"][0]["poll"] == "15m"
    rows = profiles.history(orch.store, project)
    assert [row.state for row in rows] == ["revoked", "approved"]
    assert rows[0].revoked_at is not None


def test_approving_the_approved_hash_again_keeps_the_approval(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)
    write(repo, REFORMATTED)
    orch.approve_profile(project)
    assert len(profiles.history(orch.store, project)) == 1


def test_revoking_drops_the_approval(orch: Orchestrator, repo: Path, project: str) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)

    revoked = orch.revoke_profile(project)

    assert revoked.state == "approved"  # as it was
    status = orch.profile_status(project)
    assert (status.state, status.profile) == (profiles.UNAPPROVED, None)
    with pytest.raises(OrchestratorError, match="no approved profile"):
        orch.revoke_profile(project)
    (repo / ".orch" / "project.toml").unlink()
    assert orch.profile_status(project).state == profiles.NONE


def test_approval_refuses_errors_a_missing_file_and_a_changed_hash(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    with pytest.raises(OrchestratorError, match="no profile file"):
        orch.approve_profile(project)
    write(repo, "version = 7\n")
    with pytest.raises(OrchestratorError, match="has errors"):
        orch.approve_profile(project)
    write(repo, PROFILE)
    with pytest.raises(OrchestratorError, match="changed since it was shown"):
        orch.approve_profile(project, "0" * 64)
    assert profiles.history(orch.store, project) == []


def test_keys_known_since_the_approval_wait_for_another(
    orch: Orchestrator, repo: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An approval by a version that did not know a key: a later version that knows it
    holds it back (reapprove) and applies the rest; approving again applies it."""
    write(repo, PROFILE.replace('base = "main"', 'base = "main"\nchecks = "make test"'))
    with monkeypatch.context() as older:  # only this patch ends with the block
        older.setattr(profiles, "CONVENTION_KEYS", ("branch", "base"))
        status = orch.approve_profile(project)
        assert status.unknown == ["conventions.checks"]
        assert "checks" not in status.profile["conventions"]  # unknown: never applied

    status = orch.profile_status(project)

    assert (status.state, status.held) == (profiles.REAPPROVE, ["conventions.checks"])
    assert status.profile["conventions"] == {"base": "main", "branch": "feature/{ticket}-{slug}"}
    assert orch.approve_profile(project).state == profiles.APPROVED
    assert orch.effective_profile(project)["conventions"]["checks"] == "make test"


def test_the_profile_is_read_from_the_main_checkout_only(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    assert profiles.path_of(orch.project(project).path) == repo / ".orch" / "project.toml"


# -- the project's removal and registration ---------------------------------


def test_removing_a_project_deletes_its_profile_rows(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)
    write(repo, PROFILE.replace("5m", "15m"))
    orch.approve_profile(project)

    orch.remove_project(project)

    assert profiles.history(orch.store, project) == []


def test_adding_a_project_sweeps_rows_an_older_version_left(orch: Orchestrator, repo: Path) -> None:
    profiles.approve(orch.store, "demo", profiles.parse(PROFILE))  # a project rm by older code
    write(repo, PROFILE)

    orch.add_project(str(repo), "demo", "fake")

    assert profiles.history(orch.store, "demo") == []
    assert orch.profile_status("demo").state == profiles.UNAPPROVED


# -- MCP --------------------------------------------------------------------


@pytest.fixture
def two(orch: Orchestrator, repo: Path, tmp_path: Path, project: str) -> str:
    other = tmp_path / "other"
    other.mkdir()
    subprocess.run(["git", "-C", str(other), "init", "-q", "-b", "main"], check=True)
    return orch.add_project(str(other), "other", "fake").name


def test_list_projects_shows_a_compact_profile(
    orch: Orchestrator, repo: Path, project: str, two: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    write(repo, PROFILE)
    orch.approve_profile(project)

    listed = {entry["name"]: entry["profile"] for entry in mcp_server.list_projects()}

    assert listed["other"] == {"state": "none"}
    assert listed[project] == {
        "state": "approved",
        "summary": "Python web service. One PR per ticket.",
        "roles": {"worker": ["claude", "codex"]},
        "sources": [{"name": "tasks"}, {"name": "tracker"}],
    }
    write(repo, PROFILE + "\n# x\n[later]\na = 1\n")
    assert mcp_server.list_projects()[0]["profile"]["state"] == "drift"


@pytest.mark.parametrize("text", HOSTILE.values(), ids=HOSTILE.keys())
def test_a_hostile_profile_breaks_neither_the_listing_nor_the_cli(
    orch: Orchestrator, repo: Path, project: str, two: str, text: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    write(repo, text)

    listed = {entry["name"]: entry["profile"] for entry in mcp_server.list_projects()}

    assert listed == {project: {"state": "unapproved"}, "other": {"state": "none"}}
    assert mcp_server.get_project_profile(project)["file"]["errors"]
    result = CliRunner().invoke(cli.app, ["project", "profile", "lint", project])
    assert result.exit_code == 1 and type(result.exception) is SystemExit  # no traceback


def test_one_unreadable_profile_does_not_break_the_listing(
    orch: Orchestrator, project: str, two: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    real = profiles.status

    def failing(store, name, path):
        if name == project:
            raise PermissionError("denied")
        return real(store, name, path)

    monkeypatch.setattr(profiles, "status", failing)

    listed = {entry["name"]: entry["profile"] for entry in mcp_server.list_projects()}

    assert listed[project] == {"state": "unavailable", "error": "PermissionError: denied"}
    assert listed["other"] == {"state": "none"}


def test_get_project_profile_for_the_orchestrator_and_a_scoped_lead(
    orch: Orchestrator, repo: Path, project: str, two: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    write(repo, PROFILE)
    orch.approve_profile(project)
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    assert mcp_server.get_project_profile("other")["state"] == "none"
    reply = mcp_server.get_project_profile(project)
    assert reply["state"] == "approved" and reply["applies"] == "file"
    assert reply["profile"]["roles"]["worker"]["codex"] == "implementer"
    json.dumps(reply)  # what the tool sends

    monkeypatch.setenv("ORCH_AGENT_ID", lead(orch, project))

    assert mcp_server.get_project_profile(project)["project"] == project
    with pytest.raises(OrchestratorError, match="only act within project 'demo'"):
        mcp_server.get_project_profile("other")
    assert [entry["name"] for entry in mcp_server.list_projects()] == [project]


# -- the command line -------------------------------------------------------


def test_cli_lint_show_approve_revoke(orch: Orchestrator, repo: Path, project: str) -> None:
    runner = CliRunner()
    result = runner.invoke(cli.app, ["project", "profile", "lint", project])
    assert result.exit_code == 1 and "no profile file" in result.output

    write(repo, PROFILE + "\n[later]\na = 1\n")
    result = runner.invoke(cli.app, ["project", "profile", "lint", project])
    assert result.exit_code == 0, result.output
    assert "unknown key: later" in result.output and "ok " in result.output

    result = runner.invoke(cli.app, ["project", "profile", project])  # show by default
    assert result.exit_code == 0 and "profile:   unapproved" in result.output

    result = runner.invoke(cli.app, ["project", "profile", "approve", project], input="n\n")
    assert result.exit_code == 1 and orch.profile_status(project).state == "unapproved"
    result = runner.invoke(cli.app, ["project", "profile", "approve", project], input="y\n")
    assert result.exit_code == 0, result.output
    assert "role:      worker: claude=implementer, codex=implementer" in result.output
    assert "approved demo" in result.output

    result = runner.invoke(cli.app, ["project", "profile", "show", project, "--json"])
    assert json.loads(result.output)["state"] == "approved"

    result = runner.invoke(cli.app, ["project", "profile", "revoke", project])
    assert result.exit_code == 0 and "revoked the approval of demo" in result.output
    result = runner.invoke(cli.app, ["project", "profile", "revoke", project])
    assert result.exit_code == 1 and "no approved profile" in result.output


def test_cli_lint_reports_errors(orch: Orchestrator, repo: Path, project: str) -> None:
    write(repo, "version = 1\nwhen = 2026-12-01\n")
    result = CliRunner().invoke(cli.app, ["project", "profile", "lint", project])
    assert result.exit_code == 1 and "date and time values" in result.output
    result = CliRunner().invoke(cli.app, ["project", "profile", "approve", project, "--yes"])
    assert result.exit_code == 1 and "cannot approve" in result.output
