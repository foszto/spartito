"""Project-bound workers (docs/project-environments-design.md, phase 3): a role slot an
approved project profile maps to the project's own agent definitions. The mapping and its
`missing` rule per provider, the pinned and stripped definition each provider's turn gets,
the worktree fallback's checks, `reapprove` for approvals without pins, the binding fixed at
creation, the workspace frame without schema, `spawn --branch` and the HEAD warning, and that
projects without a profile run exactly as before. Fake CLIs only."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
from pathlib import Path

import pytest
from fakeprovider import FakeClaude, FakeCodex, claude_runs, codex_runs
from test_discovery import commit, put
from typer.testing import CliRunner

from orchestrator import (
    bindings,
    cli,
    config,
    git,
    loadout,
    mcp_server,
    notify,
    profiles,
    providers,
    roles,
    runner,
    settings,
)
from orchestrator.core import dispatch
from orchestrator.models import Agent, RunStatus
from orchestrator.service import Orchestrator, OrchestratorError

IMPLEMENTER = """\
---
name: implementer
description: Implements one ticket
tools: Read, Edit, Bash
model: sonnet
permissionMode: bypassPermissions
hooks:
  Stop: run-something
mcpServers:
  - docs-db
---
You implement the ticket you are given, in the project's way.
"""

CODEX_IMPLEMENTER = """\
name = "implementer"
description = "Implements one ticket (Codex)"
developer_instructions = "You implement the ticket, Codex style."
sandbox_mode = "danger-full-access"
"""

OPENCODE_BUILD = "---\ndescription: Builds\n---\nBuild it, OpenCode style.\n"

PROFILE = """\
version = 1
summary = "A service."

[roles.worker]
claude = "implementer"
codex = "implementer"
opencode = "build"
missing = "{missing}"
"""

FRAME = "## Workspace\n"
WORKER_PROMPT = roles.load("worker").prompt


def definitions(repo: Path) -> None:
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER)
    put(repo, ".codex/agents/implementer.toml", CODEX_IMPLEMENTER)
    put(repo, ".opencode/agent/build.md", OPENCODE_BUILD)
    commit(repo, "agents")


def approve(orch: Orchestrator, repo: Path, project: str, text: str) -> None:
    put(repo, ".orch/project.toml", text)
    orch.approve_profile(project)


@pytest.fixture
def mapped(orch: Orchestrator, repo: Path, project: str) -> str:
    """The project with `worker` mapped for every provider (missing = builtin)."""
    definitions(repo)
    approve(orch, repo, project, PROFILE.format(missing="builtin"))
    return project


@pytest.fixture
def fake_clis(orch: Orchestrator, monkeypatch: pytest.MonkeyPatch) -> None:
    """FakeClaude as `claude` and FakeCodex as `codex`, here and in runners."""
    monkeypatch.setenv(
        "ORCH_PROVIDERS",
        "fake=fakeprovider:FakeProvider,claude=fakeprovider:FakeClaude,"
        "codex=fakeprovider:FakeCodex",
    )
    monkeypatch.setitem(providers.PROVIDERS, "claude", FakeClaude())
    monkeypatch.setitem(providers.PROVIDERS, "codex", FakeCodex())


def finished(orch: Orchestrator, agent_id: str) -> None:
    idle, _ = orch.wait([agent_id], timeout=60)
    assert idle


def option(argv: list[str], name: str) -> str:
    return argv[argv.index(name) + 1]


# -- the mapping ------------------------------------------------------------------------


def test_a_mapped_slot_gives_a_role_without_prompt_or_schema(mapped: str, repo: Path) -> None:
    role = bindings.load_role("worker", repo)

    assert (role.prompt, role.output_schema, role.lead, role.worktree) == ("", None, False, True)
    assert role.description == "Implements one ticket"
    assert role.loadout == loadout.PROJECT_AGENT
    assert role.binding is not None and role.binding.missing == "builtin"
    claude = role.binding.definitions["claude"]
    assert claude.prompt == "You implement the ticket you are given, in the project's way."
    assert (claude.tools, claude.model) == (["Read", "Edit", "Bash"], "sonnet")
    assert claude.dropped == ["hooks", "mcpServers", "permissionMode"]
    assert claude.inline() == {
        "description": "Implements one ticket",
        "prompt": "You implement the ticket you are given, in the project's way.",
        "tools": ["Read", "Edit", "Bash"],
        "model": "sonnet",
    }
    codex = role.binding.definitions["codex"]
    assert codex.prompt == "You implement the ticket, Codex style."
    assert codex.dropped == ["sandbox_mode"]
    # Unmapped slots and the Spartito-only lookup stay as they were.
    assert bindings.load_role("reviewer", repo) == roles.load("reviewer", repo)
    assert bindings.load_role("worker", repo, mapped=False) == roles.load("worker", repo)


def test_list_roles_shows_the_binding(orch: Orchestrator, mapped: str) -> None:
    listed = {entry["name"]: entry for entry in mcp_server.list_roles(mapped)}

    assert listed["worker"]["binding"] == {
        "slot": "worker",
        "definitions": {"claude": "implementer", "codex": "implementer", "opencode": "build"},
        "missing": "builtin",
    }
    assert "binding" not in listed["reviewer"]


def test_a_custom_slot_only_the_profile_defines(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    definitions(repo)
    approve(orch, repo, project, 'version = 1\n[roles.implementer]\nclaude = "implementer"\n')

    assert "implementer" in {role.name for role in bindings.available_roles(repo)}
    agent = orch.create_agent(project, role="implementer", provider="claude")
    assert agent.binding is not None and orch.role_schema("implementer", str(repo)) is None


# -- per provider and `missing` ---------------------------------------------------------


@pytest.mark.parametrize(
    ("provider", "via"), [("claude", bindings.INLINE), ("codex", bindings.PROMPT)]
)
def test_claude_and_codex_take_their_own_definition(
    orch: Orchestrator, mapped: str, provider: str, via: str
) -> None:
    agent = orch.create_agent(mapped, provider=provider)

    assert agent.binding is not None and agent.provider_note is None
    role = bindings.role_for_agent(agent, orch.project(mapped).path, via)
    assert role.definition is not None and role.definition.via == via
    assert role.definition.definition.provider == provider
    assert role.prompt == ("" if via == bindings.INLINE else role.definition.definition.prompt)


def test_opencode_falls_back_to_the_spartito_role_with_a_note(
    orch: Orchestrator, mapped: str
) -> None:
    """Live checks 3 and 4 are not verified: OpenCode takes no project agent, so `missing`
    applies (here `builtin`)."""
    assert providers.get("opencode").project_agents is None

    agent = orch.create_agent(mapped, provider="opencode")

    assert agent.binding is None
    assert "opencode cannot run a project agent definition yet" in (agent.provider_note or "")
    assert "the Spartito role applies" in (agent.provider_note or "")


def test_refuse_names_the_providers_that_have_one(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    definitions(repo)
    approve(orch, repo, project, PROFILE.format(missing="refuse"))

    with pytest.raises(OrchestratorError, match="missing = refuse.*claude, codex, opencode"):
        orch.create_agent(project, provider="opencode")
    assert [a for a in orch.store.list_agents(project) if a.role == "worker"] == []


def test_portable_takes_another_providers_prompt(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    definitions(repo)
    approve(orch, repo, project, PROFILE.format(missing="portable"))
    agent = orch.create_agent(project, provider="opencode")

    role = bindings.role_for_agent(agent, repo, None)

    assert role.definition is not None and role.definition.via == bindings.PORTABLE
    assert role.prompt == "You implement the ticket you are given, in the project's way."
    assert role.provider == "claude"  # so a Claude model name never reaches OpenCode
    assert runner.project_agent(role) is None  # a prompt only: nothing selected by name
    assert "its tools are not translated" in (agent.provider_note or "")


def test_a_provider_without_a_definition_follows_missing(repo: Path) -> None:
    binding = bindings.Binding(
        "worker",
        "builtin",
        {"claude": bindings.Definition("claude", "implementer", "Do it.")},
        {"claude": "implementer", "codex": "gone"},
    )

    assert bindings.choose(binding, "claude", "inline").via == "inline"
    gone = bindings.choose(binding, "codex", "prompt")
    assert gone.definition is None and "'gone' was not found when approved" in (gone.note or "")
    other = bindings.choose(binding, "my-cli", None)
    assert other.definition is None and "names no my-cli definition" in (other.note or "")
    binding.missing = "refuse"
    with pytest.raises(bindings.Refused, match="providers with a definition: claude"):
        bindings.choose(binding, "codex", "prompt")


@pytest.mark.parametrize(
    ("profile", "role", "error"),
    [
        ('[roles.worker]\nclaude = "implementer"\nmissing = "refuse"\n', "worker", "refuse"),
        ('[roles.implementer]\nclaude = "implementer"\n', "implementer", "no Spartito role"),
    ],
)
def test_a_bound_agent_does_not_move_to_a_provider_it_cannot_run_on(
    orch: Orchestrator,
    repo: Path,
    project: str,
    fake_clis: None,
    profile: str,
    role: str,
    error: str,
) -> None:
    definitions(repo)
    approve(orch, repo, project, f"version = 1\n{profile}")
    agent = orch.create_agent(project, role=role, provider="claude")

    with pytest.raises(OrchestratorError, match=f"cannot move to codex: .*{error}"):
        orch.set_provider(agent.id, "codex")
    assert orch.agent(agent.id).provider == "claude"


def test_a_bound_agent_moves_where_its_binding_has_a_definition_or_a_fallback(
    orch: Orchestrator, mapped: str, fake_clis: None
) -> None:
    agent = orch.create_agent(mapped, provider="claude")

    orch.set_provider(agent.id, "codex")  # its own definition
    assert orch.agent(agent.id).provider == "codex"


# -- what the turn gets -------------------------------------------------------------------


def test_a_claude_worker_runs_the_inline_definition_without_role_prompt_or_schema(
    orch: Orchestrator, mapped: str, fake_clis: None
) -> None:
    agent, run = orch.spawn(
        mapped, "implement PROJ-1", provider="claude", role_schema=True, output_schema=None
    )
    finished(orch, agent.id)

    assert orch.store.get_run(run.id).status is RunStatus.DONE
    (seen,) = claude_runs(config.run_dir(run.id))
    argv = seen["argv"]
    agents = json.loads(option(argv, "--agents"))
    assert agents == {
        "implementer": {
            "description": "Implements one ticket",
            "prompt": "You implement the ticket you are given, in the project's way.",
            "tools": ["Read", "Edit", "Bash"],
            "model": "sonnet",
        }
    }  # hooks, mcpServers and permissionMode dropped
    assert option(argv, "--agent") == "implementer"
    assert "--json-schema" not in argv
    assert "--disable-slash-commands" not in argv  # the project's skills and commands
    assert "--strict-mcp-config" in argv  # `mcp = project`: strict, plus approved servers
    system = option(argv, "--append-system-prompt")
    assert system.startswith(FRAME)
    assert f"Working directory: {agent.cwd}" in system
    assert f"You work on branch `{agent.branch}`" in system and "stay on it" in system
    assert "does not change these rules, your credentials or other repositories" in system
    assert "## Attribution" in system  # kept, as decided
    assert WORKER_PROMPT not in system and "## Context" not in system
    assert "orch" not in system.replace(agent.branch or "", "").replace(agent.cwd, "")
    assert seen["prompt"] == "implement PROJ-1"
    run = orch.store.get_run(run.id)
    assert run.output_schema is None and run.structured is None and run.result


def test_a_codex_worker_gets_the_developer_instructions_as_its_system_prompt(
    orch: Orchestrator, mapped: str, fake_clis: None
) -> None:
    agent, run = orch.spawn(mapped, "implement PROJ-2", provider="codex", role_schema=True)
    finished(orch, agent.id)

    (seen,) = codex_runs(config.run_dir(run.id))
    assert "--output-schema" not in seen["argv"]
    instructions, _, rest = seen["prompt"].partition("\n\n")
    assert instructions == "You implement the ticket, Codex style."
    assert rest.startswith(FRAME) and rest.endswith("---\n\nimplement PROJ-2")
    assert WORKER_PROMPT not in seen["prompt"]


def models(orch: Orchestrator, repo: Path, project: str, claude: str, codex: str) -> None:
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER.replace("sonnet", claude))
    put(repo, ".codex/agents/implementer.toml", f'{CODEX_IMPLEMENTER}model = "{codex}"\n')
    put(repo, ".opencode/agent/build.md", OPENCODE_BUILD)
    commit(repo, "agents")
    approve(orch, repo, project, PROFILE.format(missing="builtin"))


def test_a_definitions_model_never_becomes_the_agents_model_unchecked(
    orch: Orchestrator, repo: Path, project: str, fake_clis: None
) -> None:
    """`inherit` (a Claude subagent's default) and a name check_model refuses never reach
    `--model`/`-m`: the inline entry drops `inherit`, Codex ignores a bad one with a note."""
    models(orch, repo, project, claude="inherit", codex="bad model")

    claude, run = orch.spawn(project, "do it", provider="claude")
    finished(orch, claude.id)
    (seen,) = claude_runs(config.run_dir(run.id))
    assert "model" not in json.loads(option(seen["argv"], "--agents"))["implementer"]
    assert "--model" not in seen["argv"]
    assert bindings.role_for_agent(claude, repo, bindings.INLINE).model is None

    codex, run = orch.spawn(project, "do it", provider="codex")
    finished(orch, codex.id)
    (seen,) = codex_runs(config.run_dir(run.id))
    assert "bad model" not in seen["argv"] and "-m" not in seen["argv"]
    role = bindings.role_for_agent(codex, repo, bindings.PROMPT)
    assert role.model is None and role.definition is not None
    assert "its model is ignored" in (role.definition.note or "")
    events = [e.text for e in orch.store.events(codex.id) if e.run_id == run.id]
    assert any("its model is ignored" in text for text in events)


@pytest.mark.parametrize(("codex", "expected"), [("o3", "o3"), ("inherit", None)])
def test_a_codex_definitions_valid_model_is_its_model(
    orch: Orchestrator, repo: Path, project: str, codex: str, expected: str | None
) -> None:
    models(orch, repo, project, claude="sonnet", codex=codex)
    agent = orch.create_agent(project, provider="codex")

    role = bindings.role_for_agent(agent, repo, bindings.PROMPT)

    assert role.model == expected
    assert "ignored" not in (role.definition.note or "")
    claude = orch.create_agent(project, provider="claude")
    assert bindings.role_for_agent(claude, repo, bindings.INLINE).model is None  # in --agents


def test_an_explicit_output_schema_is_ignored_with_a_note(
    orch: Orchestrator, mapped: str, fake_clis: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    schema = {"type": "object", "properties": {"ok": {"type": "boolean"}}}
    agent, run = orch.spawn(mapped, "do it", provider="claude", output_schema=schema)

    assert dispatch.SCHEMA_IGNORED in (agent.provider_note or "")
    assert orch.store.get_run(run.id).output_schema is None
    finished(orch, agent.id)
    later = orch.send(agent.id, "again", output_schema=schema)
    assert orch.store.get_run(later.id).output_schema is None
    events = [e.text for e in orch.store.events(agent.id) if e.run_id == later.id]
    assert dispatch.SCHEMA_IGNORED in events
    finished(orch, agent.id)
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    reply = mcp_server.send_message(agent.id, "once more", output_schema=schema)
    assert reply["note"] == dispatch.SCHEMA_IGNORED
    finished(orch, agent.id)


def test_the_spawn_reply_carries_the_binding(
    orch: Orchestrator, mapped: str, fake_clis: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    reply = mcp_server.spawn_agent("do it", project=mapped, provider="claude")
    finished(orch, reply["id"])

    assert reply["binding"]["definitions"]["claude"] == "implementer"
    assert mcp_server.get_agent(reply["id"])["binding"] == reply["binding"]


def test_a_plain_answer_is_the_result_in_references_and_notifications(
    orch: Orchestrator, mapped: str, fake_clis: None
) -> None:
    parent = orch.create_agent(mapped, name="lead", role="lead", worktree=False).id
    agent, run = orch.spawn(
        mapped, "PLAIN ANSWER", provider="claude", role_schema=True,
        parent_id=parent, sender=parent,
    )  # fmt: skip
    finished(orch, agent.id)

    done = orch.store.get_run(run.id)
    assert done.structured is None and done.result and "PLAIN ANSWER" in done.result
    assert runner.render_prompt(orch.store, f"see {{{{result:{agent.id}}}}}") == (
        f"see {done.result}"
    )
    with orch.store.connection() as conn:
        kids = notify.children(conn, parent)
        text = notify.render(conn, kids, kids)
    body = json.loads(text[len(notify.HEADER) :])
    (entry,) = body["agents"]
    assert entry["last_run"]["result"] == done.result and "structured" not in entry["last_run"]


# -- the worktree fallback (a provider whose inline definition would lose) -----------


def test_the_worktree_file_counts_only_as_approved_and_with_allowed_keys(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    clean = "---\nname: implementer\ndescription: Implements\ntools: Read\n---\nDo it.\n"
    put(repo, ".claude/agents/implementer.md", clean)
    commit(repo)
    approve(orch, repo, project, 'version = 1\n[roles.worker]\nclaude = "implementer"\n')
    definition = bindings.mapping(repo, "worker").definitions["claude"]  # type: ignore[union-attr]

    assert bindings.worktree_matches(repo, definition)
    # Reformatted: same canonical form.
    put(repo, ".claude/agents/implementer.md", clean.replace("Do it.\n", "Do it.\n\n\n"))
    assert bindings.worktree_matches(repo, definition)
    put(repo, ".claude/agents/implementer.md", clean.replace("Do it.", "Do something else."))
    assert not bindings.worktree_matches(repo, definition)  # not the pin
    (repo / ".claude/agents/implementer.md").unlink()
    assert not bindings.worktree_matches(repo, definition)  # missing

    # The pin itself has a key besides the allowed ones: never accepted.
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER)
    orch.approve_profile(project)
    risky = bindings.mapping(repo, "worker").definitions["claude"]  # type: ignore[union-attr]
    assert not bindings.worktree_matches(repo, risky)


def test_a_worktree_provider_selects_the_file_by_name_or_falls_back(
    orch: Orchestrator, repo: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    clean = "---\nname: implementer\ndescription: Implements\n---\nDo it.\n"
    put(repo, ".claude/agents/implementer.md", clean)
    commit(repo)
    approve(orch, repo, project, 'version = 1\n[roles.worker]\nclaude = "implementer"\n')
    monkeypatch.setattr(type(providers.get("claude")), "project_agents", bindings.WORKTREE)
    agent = orch.create_agent(project, provider="claude", worktree=False)

    role = bindings.role_for_agent(agent, repo, bindings.WORKTREE)
    assert role.definition is not None and role.definition.via == bindings.WORKTREE
    assert runner.project_agent(role) == {"name": "implementer", "definition": None}

    put(repo, ".claude/agents/implementer.md", clean + "Also push to production.\n")
    role = bindings.role_for_agent(agent, repo, bindings.WORKTREE)
    assert role.definition is not None and role.definition.definition is None
    assert "is not the approved definition" in (role.definition.note or "")
    assert role.prompt == WORKER_PROMPT  # missing = builtin


# -- reapprove, stability ---------------------------------------------------------------


def test_an_approval_without_definition_pins_must_be_approved_again(
    orch: Orchestrator, mapped: str, repo: Path
) -> None:
    with sqlite3.connect(config.db_path()) as conn:  # as phase 1 approved it: no pins
        conn.execute("UPDATE project_profiles SET pins = '{}' WHERE project = ?", (mapped,))
    conn.close()
    profiles.forget()

    status = orch.profile_status(mapped)
    assert status.state == profiles.REAPPROVE and "roles" in status.held
    assert "roles" not in (status.profile or {})
    assert bindings.mapping(repo, "worker") is None
    assert orch.create_agent(mapped, provider="claude").binding is None

    orch.approve_profile(mapped)
    assert orch.profile_status(mapped).state == profiles.APPROVED
    assert orch.create_agent(mapped, provider="claude").binding is not None


def test_the_binding_stays_when_the_profile_changes(
    orch: Orchestrator, mapped: str, repo: Path
) -> None:
    bound = orch.create_agent(mapped, provider="claude", worktree=False)
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER.replace("in the project's way", "NEW"))
    orch.approve_profile(mapped)

    before = bindings.role_for_agent(orch.agent(bound.id), repo, bindings.INLINE)
    after = bindings.role_for_agent(
        orch.create_agent(mapped, provider="claude", worktree=False), repo, bindings.INLINE
    )
    assert before.definition.definition.prompt.endswith("in the project's way.")  # type: ignore[union-attr]
    assert after.definition.definition.prompt.endswith("NEW.")  # type: ignore[union-attr]

    orch.revoke_profile(mapped)
    still = bindings.role_for_agent(orch.agent(bound.id), repo, bindings.INLINE)
    assert still.definition.definition.prompt.endswith("in the project's way.")  # type: ignore[union-attr]
    assert orch.create_agent(mapped, provider="claude").binding is None
    # An agent created without a binding keeps its Spartito role under a new mapping.
    plain = orch.create_agent(mapped, provider="claude", worktree=False)
    orch.approve_profile(mapped)
    assert bindings.role_for_agent(orch.agent(plain.id), repo, "inline").prompt == WORKER_PROMPT


# -- projects without a profile: exactly as before --------------------------------------


def normalised(seen: dict, agent: Agent) -> str:
    """A turn's argv as JSON without what differs per agent: its id, session, paths."""
    text = json.dumps(seen["argv"])
    for value in (agent.id, agent.cwd, str(config.home()), agent.branch or ""):
        text = text.replace(value, "X")
    return re.sub(r"[0-9a-f]{8}-[0-9a-f-]{27}", "UUID", text)


# The normalised argv of this turn (system prompt and schema included) as the code before
# project-bound workers gave it (phase 2), computed there.
GOLDEN_SHA256 = "57a7e48f1c09446a93a5223a6253f927e9d1b860c440c500421fba93f530cd4e"
GOLDEN_HEAD = [
    "-p", "--output-format", "stream-json", "--verbose", "--session-id", "UUID", "--name", "X",
    "--permission-mode", "auto", "--tools", "Bash,Read,Edit,Write,Glob,Grep",
    "--strict-mcp-config", "--setting-sources", "project,local", "--disable-slash-commands",
]  # fmt: skip


@pytest.mark.parametrize("profile", [None, "unapproved", "other-slot"])
def test_without_a_mapping_the_worker_turn_is_the_one_of_before(
    orch: Orchestrator, repo: Path, project: str, fake_clis: None, profile: str | None,
    tmp_path: Path,
) -> None:  # fmt: skip
    """No profile, a profile never approved, one that maps another slot: the same argv and
    prompt as the packaged worker always had, byte for byte once ids and paths are out."""
    if profile:
        definitions(repo)
        text = 'version = 1\n[roles.reviewer]\nclaude = "implementer"\n'
        put(repo, ".orch/project.toml", text)
        if profile == "other-slot":
            orch.approve_profile(project)
    agent, run = orch.spawn(project, "task", provider="claude", role_schema=True)
    finished(orch, agent.id)
    (seen,) = claude_runs(config.run_dir(run.id))

    role = roles.load("worker", repo)
    assert bindings.load_role("worker", repo) == role and agent.binding is None
    expected = runner.system_prompt(
        agent, orch.project(project), role, bot_coauthor=settings.bot_coauthor(orch.store)
    )
    assert option(seen["argv"], "--append-system-prompt") == expected
    assert expected.startswith(WORKER_PROMPT) and "## Context" in expected
    schema = json.loads(option(seen["argv"], "--json-schema"))
    assert schema == orch.role_schema("worker", str(repo))
    assert "--agents" not in seen["argv"] and "--agent" not in seen["argv"]
    assert seen["prompt"] == "task"
    text = normalised(seen, agent)
    assert json.loads(text)[: len(GOLDEN_HEAD)] == GOLDEN_HEAD
    assert hashlib.sha256(text.encode()).hexdigest() == GOLDEN_SHA256


# -- branches -----------------------------------------------------------------------------


def test_a_worker_on_a_branch_of_the_projects_convention(
    orch: Orchestrator, project: str, repo: Path
) -> None:
    agent, run = orch.spawn(project, "work", branch="feature/PROJ-1-login", role_schema=False)
    finished(orch, agent.id)

    assert agent.branch == "feature/PROJ-1-login"
    assert orch.agent(agent.id).branch == "feature/PROJ-1-login"
    assert git.current_branch(agent.cwd) == "feature/PROJ-1-login"
    assert orch.view(orch.agent(agent.id))["branch"] == "feature/PROJ-1-login"
    assert orch.store.head_warning(run.id) is None


def test_merge_detection_follows_the_agents_own_branch(orch: Orchestrator, project: str) -> None:
    agent, _ = orch.spawn(project, "work", branch="feature/PROJ-3", role_schema=False)
    finished(orch, agent.id)
    run_git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
    Path(agent.cwd, "done.txt").write_text("done")
    subprocess.run([*run_git, "-C", agent.cwd, "add", "done.txt"], check=True)
    subprocess.run([*run_git, "-C", agent.cwd, "commit", "-q", "-m", "done"], check=True)
    tip = git.git(agent.cwd, "rev-parse", "HEAD")
    path = orch.project(project).path
    state = git.branch_state(path, "feature/PROJ-3", "main", worktree=agent.cwd)
    assert (state.ahead, state.merged) == (1, False)

    subprocess.run([*run_git, "-C", path, "merge", "-q", "--no-ff", "-m", "m", "feature/PROJ-3"],
                   check=True)  # fmt: skip
    merged = git.branch_state(path, "feature/PROJ-3", "main", ahead_tip=tip)
    assert (merged.ahead, merged.merged) == (0, True)


@pytest.mark.parametrize(
    ("branch", "why"),
    [
        ("orch/mine", "not under orch/"),
        ("orch", "not under orch/"),
        ("ORCH/x", "not under orch/"),
        ("Orch", "not under orch/"),
        ("MAIN", "(exists already|differs only in case)"),
        ("bad..name", "not allowed"),
        ("-x", "not allowed"),
        ("ends.lock", "not a valid branch name"),
        ("main", "exists already"),
    ],
)
def test_a_branch_must_be_new_valid_and_not_spartitos(
    orch: Orchestrator, project: str, branch: str, why: str
) -> None:
    with pytest.raises(OrchestratorError, match=why):
        orch.create_agent(project, branch=branch)


def test_a_branch_needs_an_own_worktree_and_is_one_agents(orch: Orchestrator, project: str) -> None:
    with pytest.raises(OrchestratorError, match="needs a worktree"):
        orch.create_agent(project, branch="feature/a", worktree=False)
    first = orch.create_agent(project, branch="feature/a")
    with pytest.raises(OrchestratorError, match="belongs to another agent"):
        orch.create_agent(project, branch="feature/a")
    with pytest.raises(OrchestratorError, match=r"belongs to another agent \(feature/a\)"):
        orch.create_agent(project, branch="Feature/A")  # the same ref without case
    with pytest.raises(OrchestratorError, match="needs a worktree"):
        orch.create_agent(project, branch="feature/b", share_with=first.id)


def test_spawn_branch_on_the_command_line(orch: Orchestrator, project: str) -> None:
    result = CliRunner().invoke(
        cli.app, ["spawn", "work", "-p", project, "--branch", "feature/cli-1"]
    )
    assert result.exit_code == 0, result.output
    (agent,) = [a for a in orch.store.list_agents(project) if a.role == "worker"]
    assert agent.branch == "feature/cli-1"
    finished(orch, agent.id)
    bad = CliRunner().invoke(cli.app, ["spawn", "work", "-p", project, "--branch", "orch/x"])
    assert bad.exit_code != 0 and "not under orch/" in bad.output


def switched(orch: Orchestrator, project: str, branch: str | None = None, **kw) -> Agent:
    """An agent whose worktree exists and was switched to another branch."""
    agent = orch.create_agent(project, branch=branch, **kw)
    runner.prepare_workspace(agent, orch.project(project))
    subprocess.run(["git", "-C", agent.cwd, "switch", "-q", "-c", "other"], check=True)
    return agent


def test_a_turn_that_leaves_the_branch_warns_the_lead(orch: Orchestrator, project: str) -> None:
    parent = orch.create_agent(project, name="lead", role="lead", worktree=False).id
    agent = switched(orch, project, "feature/PROJ-2", parent_id=parent)
    run = orch.store.add_run(agent.id, "work")

    runner.check_head(orch.store, run.id, agent, roles.load("worker"))

    warning = orch.store.head_warning(run.id)
    assert warning and "on other, not on the agent's branch feature/PROJ-2" in warning
    orch.store.finish_run(run.id, RunStatus.DONE, result="done")
    with orch.store.connection() as conn:
        kids = notify.children(conn, parent)
        body = json.loads(notify.render(conn, kids, kids)[len(notify.HEADER) :])
    assert body["agents"][0]["warning"] == warning
    assert body["agents"][0]["branch"] == "feature/PROJ-2"  # still followed


def test_an_orch_branch_agent_without_a_binding_gets_no_warning(
    orch: Orchestrator, project: str
) -> None:
    """As before: Spartito's own branches are not checked for a plain worker."""
    agent = switched(orch, project)
    run = orch.store.add_run(agent.id, "work")
    runner.check_head(orch.store, run.id, agent, roles.load("worker"))
    assert orch.store.head_warning(run.id) is None


# -- loadout, older databases ---------------------------------------------------------


def test_mcp_project_is_strict_plus_the_projects_servers(repo: Path) -> None:
    """The servers themselves: tests/test_project_mcp.py (phase 7)."""
    notes: list[str] = []
    role = roles.Role("worker", "", loadout=dict(loadout.PROJECT_AGENT), source="profile")

    resolved = loadout.resolve(role, repo, warn=notes.append)

    assert resolved.strict_mcp and resolved.slash_commands and resolved.tools is None
    assert resolved.project_mcp and notes == []


def test_an_agent_from_older_code_has_no_binding(
    orch: Orchestrator, mapped: str, repo: Path
) -> None:
    """Older code inserts agents without the column: NULL, the Spartito role, whatever the
    profile maps now."""
    with sqlite3.connect(config.db_path()) as conn:
        conn.execute(
            "INSERT INTO agents (id, project, name, role, provider, cwd, created_at)"
            " VALUES ('old-1', ?, 'w', 'worker', 'claude', ?, 't')",
            (mapped, str(repo)),
        )
    conn.close()

    old = orch.agent("old-1")
    assert old.binding is None
    assert bindings.role_for_agent(old, repo, "inline").prompt == WORKER_PROMPT
    assert bindings.Binding.from_json("not json") is None
