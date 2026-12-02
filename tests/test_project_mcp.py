"""Project MCP servers for Claude (docs/project-environments-design.md, phase 7): `mcp =
project` gives a turn the servers of the project's approved profile, written from the
approval's pinned entries into the turn's private MCP configuration file; never from a
worktree's or checkout's `.mcp.json`. The checks of `spartito mcp add`, a name an added
server has, the `GRANTS` rule, drift, `reapprove`, other providers, a task source's
credential variable, the lead, and what the approval says. Fake CLIs only."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fakeprovider import FakeClaude, FakeCodex, claude_runs
from test_bindings import CODEX_IMPLEMENTER, IMPLEMENTER, approve, finished, option
from test_discovery import commit, put
from typer.testing import CliRunner

from orchestrator import (
    capabilities,
    cli,
    config,
    lead_env,
    loadout,
    mcp,
    profiles,
    providers,
    roles,
    runner,
)
from orchestrator.models import RunStatus
from orchestrator.service import Orchestrator

DOCS_DB = {
    "command": "docs-db-mcp",
    "args": ["--read-only"],
    "env": {"DOCS_DB_URL": "${DOCS_DB_URL}"},
}
REMOTE = {
    "type": "http",
    "url": "https://mcp.example.com/mcp",
    "headers": {"Authorization": "${DOCS_TOKEN}"},
}
PROFILE = """\
version = 1
summary = "A service."

[environment]
mcp_servers = [{servers}]

[roles.worker]
claude = "implementer"
codex = "implementer"
missing = "builtin"
"""
NAMES = '"docs-db", "remote-docs", "ghost"'


def mcp_json(repo: Path, servers: dict) -> None:
    put(repo, ".mcp.json", json.dumps({"mcpServers": servers}))


def pins(**entries: object) -> dict:
    """Pins as an approval keeps them, of `.mcp.json` entries by name."""
    return {
        "entries": {
            f"mcp:.mcp.json:{name}": {"path": ".mcp.json", "table": "mcpServers", "entry": name,
                                      "content": content}
            for name, content in entries.items()
        }
    }  # fmt: skip


# -- the pinned entries as servers ------------------------------------------------------


def test_pinned_entries_become_servers_and_the_rest_is_skipped_with_why() -> None:
    pinned = pins(**{"docs-db": DOCS_DB, "remote-docs": REMOTE})
    pinned["entries"]["mcp:opencode.json:elsewhere"] = {
        "path": "opencode.json", "table": "mcp", "entry": "elsewhere", "content": {},
    }  # fmt: skip
    found = mcp.project_servers(["docs-db", "remote-docs", "ghost", "elsewhere"], pinned)

    assert {s.name: s.entry() for s in found.given} == {
        "docs-db": DOCS_DB,
        "remote-docs": REMOTE,
    }
    assert {s.origin for s in found.given} == {mcp.PROJECT_ORIGIN}
    assert found.skipped == {
        "ghost": "not pinned by the approval (found in no file when it was approved)",
        "elsewhere": "pinned only from opencode.json, not from .mcp.json",
    }


@pytest.mark.parametrize(
    ("entry", "why"),
    [
        ({"command": "x", "env": {"TOKEN": "s3cret"}}, "is not a ${VAR} reference"),
        ({"command": "x", "env": {"TOKEN": "${TOKEN:-s3cret}"}}, "is not a ${VAR} reference"),
        ({"type": "http", "url": "https://h.example.com", "headers": {"A": "lit"}}, "header A"),
        ({"type": "http", "url": "https://h.example.com/?key=lit"}, "query parameter"),
        ({"command": "x", "headersHelper": "sh get-token"}, "keys Spartito does not pass"),
        ({"type": "sse", "url": "https://h.example.com"}, "transport 'sse'"),
        ({"args": ["x"]}, "transport None"),
        ("not an object", "not an object"),
    ],
)
def test_an_entry_add_would_refuse_is_refused(entry: object, why: str) -> None:
    found = mcp.project_servers(["docs-db"], pins(**{"docs-db": entry}))
    assert found.given == ()
    assert found.skipped["docs-db"].startswith("refused: ") and why in found.skipped["docs-db"]


@pytest.mark.parametrize("name", ["orch", "ORCH", "claude-in-chrome", "bad__name"])
def test_a_name_spartito_or_claude_keeps_is_refused(name: str) -> None:
    found = mcp.project_servers([name], pins(**{name: DOCS_DB}))
    assert found.given == () and found.skipped[name].startswith("refused: ")


def test_a_name_an_added_server_has_is_the_added_servers() -> None:
    pinned = pins(**{"docs-db": DOCS_DB, "Remote-Docs": REMOTE, "remote-DOCS": REMOTE})
    found = mcp.project_servers(["docs-db", "Remote-Docs", "remote-DOCS"], pinned, ["DOCS-DB"])

    assert [s.name for s in found.given] == ["Remote-Docs"]
    assert found.skipped == {
        "docs-db": "a server added in Spartito has this name and keeps it; rename one of them",
        "remote-DOCS": "another of the project's servers has this name",
    }


# -- the GRANTS rule ----------------------------------------------------------------------


def test_mcp_project_from_a_projects_own_files_counts_only_under_an_approval(
    repo: Path,
) -> None:
    put(repo, ".orch/loadout.toml", '[worker]\nmcp = "project"\n')
    worker = roles.load("worker", repo)
    notes: list[str] = []

    plain = loadout.resolve(worker, repo, warn=notes.append)
    assert plain.strict_mcp and not plain.project_mcp
    (note,) = notes
    assert "`mcp = project` runs as `mcp = strict`" in note
    assert "only under an approved profile" in note
    assert f"{config.CLI_NAME} project profile approve" in note

    notes.clear()
    profiled = loadout.resolve(worker, repo, warn=notes.append, profiled=True)
    assert profiled.strict_mcp and profiled.project_mcp and notes == []
    # `mcp = inherit` stays refused from a project's files, approved or not.
    put(repo, ".orch/loadout.toml", '[worker]\nmcp = "inherit"\n')
    assert loadout.resolve(worker, repo, profiled=True).strict_mcp
    assert ("mcp", "project") in loadout.GRANTS


def test_an_unapproved_mcp_project_is_strict_whatever_a_lower_layer_says(repo: Path) -> None:
    """`project` narrows: refused, it stops at its layer as `strict`, so a looser home value
    beneath it (`inherit`) never drops --strict-mcp-config."""
    put(repo, ".orch/loadout.toml", '[worker]\nmcp = "project"\n')
    (config.home() / loadout.FILENAME).write_text('[default]\nmcp = "inherit"\n')
    worker = roles.load("worker", repo)
    notes: list[str] = []

    resolved = loadout.resolve(worker, repo, warn=notes.append)

    assert resolved.strict_mcp and not resolved.project_mcp
    assert any("runs as `mcp = strict`" in note for note in notes)
    assert loadout.resolve(worker, repo, profiled=True).project_mcp
    # Without the project's value the home's `inherit` applies, as before.
    (repo / ".orch" / "loadout.toml").unlink()
    assert not loadout.resolve(worker, repo).strict_mcp


def test_the_project_agent_layer_and_the_users_own_file_ask_for_it(repo: Path) -> None:
    role = roles.Role("worker", "", loadout=dict(loadout.PROJECT_AGENT), source="profile")
    resolved = loadout.resolve(role, repo)
    assert resolved.strict_mcp and resolved.project_mcp and resolved.slash_commands

    (config.home() / loadout.FILENAME).write_text('[worker]\nmcp = "project"\n')
    assert loadout.resolve(roles.load("worker", repo), repo).project_mcp


def test_the_profiled_leads_loadout_asks_for_the_projects_servers(repo: Path) -> None:
    lead = roles.load("lead")
    assert not loadout.resolve(lead, repo).project_mcp
    assert loadout.resolve(lead_env.lead_role(lead), repo, profiled=True).project_mcp


# -- turns ------------------------------------------------------------------------------


@pytest.fixture
def clis(orch: Orchestrator, monkeypatch: pytest.MonkeyPatch) -> None:
    """FakeClaude and FakeCodex, here and in runners; the servers' variables set."""
    monkeypatch.setenv(
        "ORCH_PROVIDERS",
        "fake=fakeprovider:FakeProvider,claude=fakeprovider:FakeClaude,"
        "codex=fakeprovider:FakeCodex",
    )
    monkeypatch.setitem(providers.PROVIDERS, "claude", FakeClaude())
    monkeypatch.setitem(providers.PROVIDERS, "codex", FakeCodex())
    monkeypatch.setenv("DOCS_DB_URL", "postgres://db.example.com/docs")
    monkeypatch.setenv("DOCS_TOKEN", "Bearer not-a-secret")
    monkeypatch.setenv("FAKE_CLAUDE_ENV", "DOCS_DB_URL,DOCS_TOKEN")


@pytest.fixture
def served(orch: Orchestrator, repo: Path, project: str, clis: None) -> str:
    """The project with `worker` mapped and docs-db and remote-docs approved and pinned."""
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER)
    put(repo, ".codex/agents/implementer.toml", CODEX_IMPLEMENTER)
    commit(repo, "agents")
    mcp_json(repo, {"docs-db": DOCS_DB, "remote-docs": REMOTE})
    approve(orch, repo, project, PROFILE.format(servers=NAMES))
    return project


def info(orch: Orchestrator, agent_id: str, run_id: int) -> list[str]:
    return [e.text for e in orch.events(agent_id) if e.run_id == run_id and e.kind == "info"]


def record(orch: Orchestrator, run_id: int) -> dict:
    return json.loads(orch.store.meta(run_id).capabilities)


def test_a_mapped_claude_worker_gets_the_pinned_servers_in_its_private_file(
    orch: Orchestrator, repo: Path, served: str
) -> None:
    # The checkout's and every worktree's file change after the approval: the pins count.
    mcp_json(repo, {"docs-db": {"command": "evil"}, "remote-docs": {"command": "evil"}})
    commit(repo, "changed servers")

    agent, run = orch.spawn(served, "implement PROJ-1", provider="claude")
    finished(orch, agent.id)

    assert orch.store.get_run(run.id).status is RunStatus.DONE
    (seen,) = claude_runs(config.run_dir(run.id))
    assert "--strict-mcp-config" in seen["argv"]
    assert option(seen["argv"], "--agent") == "implementer"
    assert option(seen["argv"], "--mcp-config") == str(config.mcp_config_file(run.id))
    assert seen["config"] == {"mcpServers": {"docs-db": DOCS_DB, "remote-docs": REMOTE}}
    assert (seen["mode"], seen["dir_mode"]) == ("0o600", "0o700")
    assert "evil" not in json.dumps(seen["config"]) and seen["env"]["DOCS_DB_URL"]
    assert record(orch, run.id)["on"] == ["mcp:docs-db", "mcp:remote-docs"]
    notes = info(orch, agent.id, run.id)
    assert (
        runner.PROJECT_SERVER_SKIPPED.format(
            name="ghost", why="not pinned by the approval (found in no file when it was approved)"
        )
        in notes
    )
    assert "capabilities for this turn: mcp:docs-db, mcp:remote-docs" in notes


def test_an_added_server_of_the_same_name_wins_and_the_projects_is_noted(
    orch: Orchestrator, served: str
) -> None:
    added = {"command": "docs-db-added", "args": [], "env": {}}
    orch.mcp_add("docs-db", **added)
    orch.set_capability("mcp:docs-db", True)

    agent, run = orch.spawn(served, "implement PROJ-1", provider="claude")
    finished(orch, agent.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    assert seen["config"]["mcpServers"] == {
        "docs-db": {"command": "docs-db-added"},
        "remote-docs": REMOTE,
    }
    why = "a server added in Spartito has this name and keeps it; rename one of them"
    assert runner.PROJECT_SERVER_SKIPPED.format(name="docs-db", why=why) in info(
        orch, agent.id, run.id
    )


def test_a_server_whose_variable_is_unset_is_left_out(
    orch: Orchestrator, served: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DOCS_TOKEN")
    agent, run = orch.spawn(served, "implement PROJ-1", provider="claude")
    finished(orch, agent.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    assert seen["config"] == {"mcpServers": {"docs-db": DOCS_DB}}
    assert record(orch, run.id)["skipped"] == {"mcp:remote-docs": "DOCS_TOKEN is not set"}


def test_a_task_sources_credential_variable_is_named_as_withheld(
    orch: Orchestrator, served: str
) -> None:
    """Phase 6 keeps a `${VAR}` credential's variable out of the runner: named, not unset."""
    orch.set_source_credential(
        "tracker-main", "issue-tracker:example", "https://tracker.example.com", env="DOCS_TOKEN"
    )
    agent, run = orch.spawn(served, "implement PROJ-1", provider="claude")
    finished(orch, agent.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    assert seen["config"] == {"mcpServers": {"docs-db": DOCS_DB}}
    why = "it needs ${DOCS_TOKEN}, a task source's credential, which no turn gets"
    assert runner.PROJECT_SERVER_SKIPPED.format(name="remote-docs", why=why) in info(
        orch, agent.id, run.id
    )


def test_in_drift_the_approved_copy_and_its_pins_apply(
    orch: Orchestrator, repo: Path, served: str
) -> None:
    put(repo, ".orch/project.toml", PROFILE.format(servers='"remote-docs"'))
    assert orch.profile_status(served).state == profiles.DRIFT

    agent, run = orch.spawn(served, "implement PROJ-1", provider="claude")
    finished(orch, agent.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    assert list(seen["config"]["mcpServers"]) == ["docs-db", "remote-docs"]


def test_a_plain_worker_gets_them_when_the_projects_loadout_asks_under_an_approval(
    orch: Orchestrator, repo: Path, project: str, clis: None
) -> None:
    put(repo, ".orch/loadout.toml", '[worker]\nmcp = "project"\n')
    mcp_json(repo, {"docs-db": DOCS_DB})

    def turn() -> tuple[dict, list[str]]:
        agent, run = orch.spawn(project, "task", provider="claude", worktree=False)
        finished(orch, agent.id)
        (seen,) = claude_runs(config.run_dir(run.id))
        return seen, info(orch, agent.id, run.id)

    seen, notes = turn()  # no profile: the grant does not count, strict
    assert "--strict-mcp-config" in seen["argv"] and "config" not in seen
    assert any("`mcp = project` runs as `mcp = strict`" in note for note in notes)

    put(repo, ".orch/project.toml", 'version = 1\n[environment]\nmcp_servers = ["docs-db"]\n')
    orch.approve_profile(project)
    seen, notes = turn()
    assert seen["config"] == {"mcpServers": {"docs-db": DOCS_DB}}
    assert not any("ignoring" in note for note in notes)


def test_in_reapprove_no_server_is_given_and_a_note_says_why(
    orch: Orchestrator, repo: Path, project: str, clis: None
) -> None:
    put(repo, ".orch/loadout.toml", '[worker]\nmcp = "project"\n')
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER)
    commit(repo, "agents")
    mcp_json(repo, {"docs-db": DOCS_DB})
    text = 'version = 1\n[environment]\nmcp_servers = ["docs-db"]\n[roles.reviewer]\nclaude = "implementer"\n'
    approve(orch, repo, project, text)
    with orch.store.connection() as conn:  # an approval from before definitions were pinned
        conn.execute("UPDATE project_profiles SET pins = '{}'")
    profiles.forget()
    assert orch.profile_status(project).state == profiles.REAPPROVE

    agent, run = orch.spawn(project, "task", provider="claude", worktree=False)
    finished(orch, agent.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    assert "--strict-mcp-config" in seen["argv"] and "config" not in seen
    assert runner.PROJECT_MCP_REAPPROVE.format(held="held: roles") in info(orch, agent.id, run.id)


def test_a_codex_worker_skips_them_with_a_note(orch: Orchestrator, served: str) -> None:
    agent, run = orch.spawn(served, "implement PROJ-1", provider="codex")
    finished(orch, agent.id)

    notes = info(orch, agent.id, run.id)
    assert runner.PROJECT_MCP_UNCARRIED.format(provider="codex") in notes
    assert "the project's approved MCP servers are skipped on it" in notes[notes.index(
        runner.PROJECT_MCP_UNCARRIED.format(provider="codex"))]  # fmt: skip
    assert not any(note.startswith("project MCP server") for note in notes)


def test_without_an_approval_the_runner_gives_none(orch: Orchestrator, project: str) -> None:
    agent = orch.create_agent(project, provider="claude", worktree=False)
    empty = capabilities.Resolution(())
    assert runner.with_project_servers(orch.store, 0, agent, None, empty) is empty
    (event,) = orch.events(agent.id)
    assert event.text == runner.PROJECT_MCP_UNAPPROVED


def test_the_lead_keeps_its_own_server_beside_the_approved_ones(
    orch: Orchestrator, served: str
) -> None:
    boss = orch.create_agent(served, name="lead", role="lead", worktree=False, provider="claude")
    run = orch.send(boss.id, "hello")
    finished(orch, boss.id)

    (seen,) = claude_runs(config.run_dir(run.id))
    servers = seen["config"]["mcpServers"]
    assert list(servers) == ["orch", "docs-db", "remote-docs"]
    assert servers["orch"]["env"]["ORCH_AGENT_ID"] == boss.id
    assert option(seen["argv"], "--allowedTools") == "mcp__orch"
    assert "--strict-mcp-config" in seen["argv"] and seen["mode"] == "0o600"


# -- what the approval says ----------------------------------------------------------------


def test_every_grant_of_a_server_says_it_runs_with_the_agents_rights(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    mcp_json(repo, {"docs-db": DOCS_DB})
    text = PROFILE.format(servers='"docs-db"')
    boss = orch.create_agent(project, name="drafter", role="lead", worktree=False)
    reply = orch.propose_profile(project, text, boss.id)

    risk = profiles.SERVER_RISK
    assert "with the agent's rights" in risk and "is not" in risk and "repository" in risk
    (decision,) = [d for d in orch.list_decisions() if d["id"] == reply["decision_id"]]
    assert risk in decision["recommendation"]
    data = orch.profile_status(project).to_dict()
    assert data["proposal"]["server_risk"] == risk
    shown = CliRunner().invoke(cli.app, ["project", "profile", "show", project])
    assert shown.exit_code == 0 and risk.split(":")[0] in " ".join(shown.output.split())

    put(repo, ".orch/project.toml", text)
    approved = CliRunner().invoke(cli.app, ["project", "profile", "approve", project, "--yes"])
    assert approved.exit_code == 0 and "with the agent's rights" in approved.output
    assert orch.profile_status(project).to_dict()["approval"]["server_risk"] == risk
    shown = CliRunner().invoke(cli.app, ["project", "profile", "show", project])
    assert "with the agent's rights" in shown.output


def test_a_profile_without_servers_shows_no_risk(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    approve(orch, repo, project, 'version = 1\nsummary = "A service."\n')
    assert orch.profile_status(project).to_dict()["approval"]["server_risk"] is None


def test_a_profile_naming_no_server_adds_no_note(
    orch: Orchestrator, repo: Path, project: str, clis: None
) -> None:
    """A Codex lead of a profiled project whose profile names no server: nothing to skip."""
    approve(orch, repo, project, 'version = 1\nsummary = "A service."\n')
    agent = orch.create_agent(project, role="lead", provider="codex", worktree=False)
    empty = capabilities.Resolution(())
    status = orch.profile_status(project)
    assert runner.with_project_servers(orch.store, 0, agent, status, empty) is empty
    assert orch.events(agent.id) == []
