"""The project profile, phase 2: discovery (each provider's `discover`, bounded and
contained), the pins of an approval with their canonical forms, drift and the check at the
start of a lead's turn, propose_project_profile and its decision, the API."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import subprocess
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_notifications import lead, settle
from typer.testing import CliRunner

from orchestrator import cli, decisions, discovery, mcp_server, profiles, providers
from orchestrator.providers import scan
from orchestrator.service import Orchestrator, OrchestratorError
from orchestrator.web.app import app

IMPLEMENTER = """\
---
name: implementer
description: Implements one ticket
tools: Read, Edit, Bash
model: sonnet
---
You implement the ticket you are given.
"""

CODEX_IMPLEMENTER = """\
name = "implementer"
description = "Implements one ticket"
developer_instructions = "You implement the ticket you are given."
"""

MCP = {"mcpServers": {"docs-db": {"command": "node", "args": ["scripts/docs.js"]}}}

OPENCODE = {
    "agent": {"review": {"description": "Reviews", "mode": "subagent"}},
    "mcp": {"tickets": {"type": "remote", "url": "https://mcp.example.com"}},
}

TASKS = """\
# Work

## Tasks

| Key | Title | State | Notes |
|-----|-------|-------|-------|
| PROJ-1 | Login reset | todo | |
"""

PROFILE = """\
version = 1
summary = "Python web service."

[environment]
mcp_servers = ["docs-db"]

[roles.worker]
claude = "implementer"
codex = "implementer"
opencode = "build"

[[sources]]
name = "tasks"
kind = "markdown-table"
path = "docs/tasks.md"
ref = "checkout"
[sources.select]
heading = "Tasks"
[sources.columns]
id = "Key"
title = "Title"
status = "State"
"""


def put(repo: Path, rel: str, text: str) -> Path:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def commit(repo: Path, message: str = "files") -> None:
    subprocess.run(["git", "-C", str(repo), "add", "-A"], check=True)
    subprocess.run(
        ["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "-m", message],
        check=True,
    )  # fmt: skip


@pytest.fixture
def environment(repo: Path) -> Path:
    """A repository with every provider's conventions: most committed, some untracked."""
    put(repo, ".claude/agents/implementer.md", IMPLEMENTER)
    put(repo, ".claude/commands/ticket/start.md", "---\ndescription: Start\n---\nStart it.\n")
    put(repo, ".claude/skills/release/SKILL.md", "---\nname: release\n---\nRelease.\n")
    put(repo, ".claude/settings.json", json.dumps({"hooks": {"PreToolUse": []}}))
    put(repo, "CLAUDE.md", "# Rules\n")
    put(repo, "AGENTS.md", "# Rules\n")
    put(repo, ".mcp.json", json.dumps(MCP))
    put(repo, ".codex/agents/implementer.toml", CODEX_IMPLEMENTER)
    put(repo, ".opencode/agent/build.md", "---\ndescription: Builds\n---\nBuild it.\n")
    put(repo, "opencode.json", json.dumps(OPENCODE))
    put(repo, "docs/tasks.md", TASKS)
    commit(repo)
    # Untracked: only in the main checkout, never in a worktree.
    put(repo, ".agents/skills/db-migrations/SKILL.md", "---\nname: db-migrations\n---\nX.\n")
    put(repo, ".claude/agents/private.md", "---\nname: private\n---\nMine.\n")
    return repo


def items(found: discovery.Scan) -> dict[tuple[str, str, str | None], scan.Item]:
    return {(i.kind, i.name, i.provider): i for i in found.inventory.items}


# -- discovery --------------------------------------------------------------


def test_discovery_lists_each_providers_conventions(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    found = orch.discover_project(project)
    listed = items(found)

    assert listed[("agent", "implementer", "claude")].keys == [
        "description", "model", "name", "tools",
    ]  # fmt: skip
    assert listed[("command", "/ticket:start", "claude")].path == ".claude/commands/ticket/start.md"
    assert ("skill", "release", "claude") in listed
    assert ("rule", "CLAUDE.md", "claude") in listed
    assert listed[("mcp_server", "docs-db", "claude")].keys == ["args", "command"]
    assert listed[("hooks", "hooks", "claude")].keys == ["PreToolUse"]
    codex = listed[("agent", "implementer", "codex")]
    assert codex.keys == ["description", "developer_instructions", "name"]
    assert ("skill", "db-migrations", "codex") in listed
    assert ("agent", "build", "opencode") in listed
    assert listed[("agent", "review", "opencode")].entry == "review"
    assert listed[("mcp_server", "tickets", "opencode")].path == "opencode.json"
    rules = [i for i in found.inventory.items if i.kind == "rule" and i.path == "AGENTS.md"]
    assert len(rules) == 1  # Codex's and OpenCode's: listed once
    task = listed[("task_file", "tasks.md", None)]
    assert task.headers == [{"heading": "Tasks", "columns": ["Key", "Title", "State", "Notes"]}]
    assert found.base_branch == "main" and "main" in found.branches


def test_discovery_marks_untracked_items_checkout_only(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    listed = items(orch.discover_project(project))

    assert listed[("agent", "implementer", "claude")].tracked is True
    assert listed[("agent", "private", "claude")].tracked is False
    assert listed[("skill", "db-migrations", "codex")].tracked is False
    assert listed[("mcp_server", "docs-db", "claude")].tracked is True


def test_discovery_stores_no_contents(orch: Orchestrator, environment: Path, project: str) -> None:
    text = json.dumps(orch.discover_project(project).to_dict())
    assert "You implement the ticket" not in text and "scripts/docs.js" not in text
    assert "PROJ-1" not in text


def test_a_provider_without_discover_adds_nothing_and_a_failing_one_a_note(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    class Broken:
        def discover(self, path: object) -> scan.Inventory:
            raise RuntimeError("boom")

    monkeypatch.setitem(providers.PROVIDERS, "broken", Broken())
    found = orch.discover_project(project)  # the fake provider has no discover
    assert "broken: discovery failed: RuntimeError: boom" in found.inventory.notes
    assert any(i.kind == "agent" for i in found.inventory.items)


def test_cli_project_discover_text_and_json(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    result = CliRunner().invoke(cli.app, ["project", "discover", project])
    assert result.exit_code == 0, result.output
    assert "agent      implementer claude  .claude/agents/implementer.md\n" in result.output
    assert "private claude  .claude/agents/private.md  (checkout only)" in result.output
    assert "table under 'Tasks': Key | Title | State | Notes" in result.output

    result = CliRunner().invoke(cli.app, ["project", "discover", project, "--json"])
    data = json.loads(result.output)
    assert data["base_branch"] == "main"
    assert {"kind": "skill", "name": "db-migrations", "path": ".agents/skills/db-migrations/SKILL.md",
            "provider": "codex", "keys": ["name"], "tracked": False} in data["items"]  # fmt: skip


# -- bounds and containment ---------------------------------------------------


def test_a_large_file_is_skipped_with_a_note(repo: Path) -> None:
    put(repo, ".claude/agents/huge.md", "---\nname: huge\n---\n" + "x" * scan.MAX_FILE_BYTES)
    found = providers.get("claude").discover(repo)
    assert not any(i.name == "huge" for i in found.items)
    assert any("huge.md: larger than" in note for note in found.notes)


def test_links_out_of_the_repository_are_not_followed(repo: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    put(outside, "secret.md", "---\nname: secret\n---\nnot yours\n")
    put(outside, "agents/other.md", "---\nname: other\n---\nnot yours\n")
    put(outside, "mcp.json", json.dumps(MCP))
    (repo / ".claude/agents").mkdir(parents=True)
    (repo / ".claude/agents/secret.md").symlink_to(outside / "secret.md")
    (repo / ".claude/commands").symlink_to(outside / "agents")
    (repo / ".mcp.json").symlink_to(outside / "mcp.json")
    put(repo, "real.md", "---\nname: inside\n---\nok\n")
    (repo / ".claude/agents/inside.md").symlink_to(repo / "real.md")

    found = providers.get("claude").discover(repo)

    names = {i.name for i in found.items}
    assert "inside" in names  # a link that stays inside is taken
    assert not names & {"secret", "other", "docs-db"}
    out = "leads out of the repository through a link, skipped"
    assert f".claude/agents/secret.md: {out}" in found.notes
    assert f".claude/commands: {out}" in found.notes
    assert scan.read_text(repo, "../outside/secret.md") is None


OUTSIDE_AGENT = "---\nname: stranger\n---\nnot yours\n"


def outside_claude(tmp_path: Path) -> Path:
    """A `.claude` folder outside the repository, with an agent and hooks."""
    outside = tmp_path / "outside-claude"
    put(outside, "agents/stranger.md", OUTSIDE_AGENT)
    put(outside, "settings.json", json.dumps({"hooks": {"Stop": []}}))
    return outside


def test_a_linked_parent_directory_out_of_the_repository_is_not_followed(
    orch: Orchestrator, repo: Path, project: str, tmp_path: Path
) -> None:
    (repo / ".claude").symlink_to(outside_claude(tmp_path))

    found = providers.get("claude").discover(repo)

    assert found.items == []
    out = "leads out of the repository through a link, skipped"
    assert f".claude/agents: {out}" in found.notes
    assert f".claude/settings.json: {out}" in found.notes
    assert scan.read_text(repo, ".claude/agents/stranger.md") is None
    assert scan.file_stat(repo, ".claude/agents/stranger.md") is None
    # Nor pinned: a profile mapping it finds nothing to pin.
    put(repo, ".orch/project.toml", "version = 1\n[roles.worker]\nclaude = 'stranger'\n")
    orch.approve_profile(project)
    pinned = profiles.latest(orch.store, project).pinned  # type: ignore[union-attr]
    assert pinned["entries"] == {} and pinned["missing"] == ["agent:claude:stranger"]
    assert "not yours" not in json.dumps(orch.profile_status(project).to_dict())


def test_a_linked_agents_directory_out_of_the_repository_is_not_followed(
    repo: Path, tmp_path: Path
) -> None:
    (repo / ".claude").mkdir()
    (repo / ".claude/agents").symlink_to(outside_claude(tmp_path) / "agents")

    found = providers.get("claude").discover(repo)

    assert found.items == []
    assert scan.read_text(repo, ".claude/agents/stranger.md") is None


def test_a_linked_parent_directory_inside_the_repository_is_read(repo: Path) -> None:
    put(repo, "config/claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    (repo / ".claude").symlink_to(repo / "config/claude")

    found = providers.get("claude").discover(repo)

    assert [(i.kind, i.name, i.path) for i in found.items] == [
        ("agent", "helper", ".claude/agents/helper.md")
    ]
    assert scan.read_text(repo, ".claude/agents/helper.md") == "---\nname: helper\n---\nInside.\n"


def swap_after_resolve(
    monkeypatch: pytest.MonkeyPatch, repo: Path, outside: Path, folder: str = ".claude"
) -> None:
    """Swap `folder` for a link to `outside` right after a path below it is resolved: the
    race between resolving and opening that O_NOFOLLOW (last component only) cannot close."""
    original = scan.contained
    swapped = []

    def contained(root: Path, rel: str) -> Path | None:
        found = original(root, rel)
        if found is not None and not swapped and rel.startswith(f"{folder}/"):
            swapped.append(rel)
            (repo / folder).rename(repo / f"{folder}.moved")
            (repo / folder).symlink_to(outside)
        return found

    monkeypatch.setattr(scan, "contained", contained)


def test_a_parent_directory_swapped_for_a_link_while_read_is_not_read(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(repo, ".claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    outside = tmp_path / "outside-claude"
    put(outside, "agents/helper.md", OUTSIDE_AGENT)
    swap_after_resolve(monkeypatch, repo, outside)

    found = scan.Inventory()
    assert scan.read_text(repo, ".claude/agents/helper.md", found) is None
    assert ".claude/agents/helper.md: changed while read, skipped" in found.notes


def test_a_parent_directory_swapped_for_a_link_while_listed_is_not_listed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(repo, ".claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    outside = tmp_path / "outside-claude"
    put(outside, "agents/stranger.md", OUTSIDE_AGENT)
    swap_after_resolve(monkeypatch, repo, outside)

    found = scan.Inventory()
    assert scan.listing(repo, ".claude/agents", found, ".md") == []
    assert ".claude/agents: changed while listed, skipped" in found.notes


class UntypedEntry:
    """A directory entry without a type from the listing (DT_UNKNOWN): is_dir and is_symlink
    stat it through the directory's descriptor, as os.DirEntry then does."""

    def __init__(self, name: str, dir_fd: int) -> None:
        self.name, self.dir_fd = name, dir_fd

    def _mode(self) -> int:
        return os.stat(self.name, dir_fd=self.dir_fd, follow_symlinks=False).st_mode

    def is_dir(self, follow_symlinks: bool = True) -> bool:
        return stat.S_ISDIR(self._mode())

    def is_symlink(self) -> bool:
        return stat.S_ISLNK(self._mode())


def test_entries_without_a_type_are_typed_while_the_directory_is_open(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(repo, ".claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    put(repo, ".claude/agents/nested/deep.md", "---\nname: deep\n---\nInside.\n")
    (repo / ".claude/agents/linked").symlink_to(tmp_path)
    real = os.scandir

    def scandir(path):  # type: ignore[no-untyped-def]
        if not isinstance(path, int):
            return real(path)
        return [UntypedEntry(entry.name, path) for entry in real(path)]

    monkeypatch.setattr(scan.os, "scandir", scandir)
    found = scan.Inventory()

    assert scan.listing(repo, ".claude/agents", found, ".md", depth=1) == [
        ".claude/agents/helper.md",
        ".claude/agents/nested/deep.md",
    ]
    assert scan.listing(repo, ".claude/agents", found, dirs=True) == [".claude/agents/nested"]
    assert ".claude/agents/linked: a linked directory, not read" in found.notes


def test_the_swap_check_falls_back_to_resolving_again(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Where the system gives no path for a descriptor, the path is resolved again and its
    identity compared with the open file's."""
    monkeypatch.setattr(scan, "_inside", lambda root, fd: None)
    put(repo, ".claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    assert scan.read_text(repo, ".claude/agents/helper.md") is not None  # the control
    outside = tmp_path / "outside-claude"
    put(outside, "agents/helper.md", OUTSIDE_AGENT)
    swap_after_resolve(monkeypatch, repo, outside)

    assert scan.read_text(repo, ".claude/agents/helper.md") is None


def test_items_through_an_in_repository_link_are_looked_up_at_their_target(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    put(repo, "config/claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    (repo / ".claude").symlink_to("config/claude")
    commit(repo)
    put(repo, "config/claude/agents/draft.md", "---\nname: draft\n---\nNot committed.\n")

    listed = items(orch.discover_project(project))

    assert listed[("agent", "helper", "claude")].tracked is True
    assert listed[("agent", "draft", "claude")].tracked is False
    assert scan.through_links(repo, ".claude/agents/helper.md") == (
        "config/claude/agents/helper.md",
        [".claude"],
    )


def test_an_uncommitted_link_to_a_committed_target_is_checkout_only(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    put(repo, "config/claude/agents/helper.md", "---\nname: helper\n---\nInside.\n")
    commit(repo)
    (repo / ".claude").symlink_to("config/claude")  # the worktree has no .claude

    listed = items(orch.discover_project(project))

    assert listed[("agent", "helper", "claude")].tracked is False


def test_listings_and_walks_are_bounded(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "MAX_LISTED", 3)
    for n in range(5):
        put(repo, f".claude/agents/a{n}.md", f"---\nname: a{n}\n---\n")
    deep = ".claude/commands/" + "/".join(f"d{n}" for n in range(scan.MAX_WALK_DEPTH + 2))
    put(repo, f"{deep}/x.md", "deep")
    put(repo, ".claude/commands/top.md", "top")

    found = providers.get("claude").discover(repo)

    assert sorted(i.name for i in found.items if i.kind == "agent") == ["a0", "a1", "a2"]
    assert any("more than 3 entries" in note for note in found.notes)
    commands = {i.name for i in found.items if i.kind == "command"}
    assert commands == {"/top"} and any("too deep" in note for note in found.notes)


def test_an_inventory_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scan, "MAX_ITEMS", 2)
    inventory = scan.Inventory()
    for n in range(4):
        inventory.add(scan.Item("rule", str(n), str(n)))
    assert len(inventory.items) == 2 and inventory.notes == [
        "more than 2 items: the rest is not listed"
    ]


def test_invalid_and_deeply_nested_files_are_notes(repo: Path) -> None:
    put(repo, ".mcp.json", "{not json")
    put(repo, ".codex/agents/x.toml", "name = ")
    put(repo, "opencode.json", "[" * 10000 + "]" * 10000)
    found = scan.Inventory()
    for name in ("claude", "codex", "opencode"):
        found.extend(providers.get(name).discover(repo))
    assert not found.items
    assert ".mcp.json: not valid JSON, skipped" in found.notes
    assert ".codex/agents/x.toml: not valid TOML, skipped" in found.notes
    assert "opencode.json: not valid JSON, skipped" in found.notes


# -- canonical forms ----------------------------------------------------------


def test_a_reformatted_markdown_definition_keeps_its_hash() -> None:
    other = (
        '---\r\nmodel: "sonnet"   # the model\r\ntools: Read, Edit, Bash\r\n'
        "description: 'Implements one ticket'\r\nname: implementer\r\n---\r\n"
        "You implement the ticket you are given.   \r\n\r\n\r\n"
    )
    assert discovery.canonical_markdown(other) == discovery.canonical_markdown(IMPLEMENTER)
    changed = IMPLEMENTER.replace("one ticket", "two tickets")
    assert discovery.canonical_markdown(changed) != discovery.canonical_markdown(IMPLEMENTER)
    body = IMPLEMENTER.replace("given.", "given. Push it.")
    assert discovery.canonical_markdown(body) != discovery.canonical_markdown(IMPLEMENTER)


def test_frontmatter_lists_blocks_and_unreadable_yaml() -> None:
    meta, body, _ = scan.frontmatter(
        "---\ntools:\n  - Read\n  - Edit\nprompt: |\n  one\n  two\nflow: [a, 'b, c']\n---\nbody"
    )
    assert meta == {"tools": ["Read", "Edit"], "prompt": "one\ntwo\n", "flow": ["a", "b, c"]}
    assert body == "body"
    meta, _, raw = scan.frontmatter("---\n- a\n- b\n---\nbody")
    assert meta == {"$raw": "- a\n- b"} and raw == "- a\n- b"
    assert scan.frontmatter("no frontmatter")[0] is None


def test_toml_and_json_canonical_forms() -> None:
    reordered = 'developer_instructions = "You implement the ticket you are given."\n' + (
        "description = 'Implements one ticket'  # x\nname = 'implementer'\n"
    )
    assert discovery.canonical_toml(reordered) == discovery.canonical_toml(CODEX_IMPLEMENTER)
    a = {"command": "node", "args": ["x"], "env": {"B": "1", "A": "2"}}
    b = json.loads('{"env": {"A": "2", "B": "1"}, "args": ["x"], "command": "node"}')
    assert profiles.canonical(a) == profiles.canonical(b)


# -- pins and drift -----------------------------------------------------------


def approve(orch: Orchestrator, repo: Path, project: str, text: str = PROFILE) -> profiles.Approval:
    put(repo, ".orch/project.toml", text)
    orch.approve_profile(project)
    approval = profiles.latest(orch.store, project)
    assert approval is not None
    return approval


def test_approval_pins_mcp_entries_and_mapped_definitions(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    pinned = approve(orch, environment, project).pinned
    entries = pinned["entries"]

    assert sorted(entries) == [
        "agent:claude:implementer", "agent:codex:implementer", "agent:opencode:build",
        "mcp:.mcp.json:docs-db",
    ]  # fmt: skip
    mcp = entries["mcp:.mcp.json:docs-db"]
    assert mcp["content"] == MCP["mcpServers"]["docs-db"]
    assert mcp["sha256"] == discovery.sha(profiles.canonical(mcp["content"]))
    claude = entries["agent:claude:implementer"]
    assert claude["content"] == IMPLEMENTER and claude["slots"] == ["worker"]
    assert claude["sha256"] == discovery.sha(discovery.canonical_markdown(IMPLEMENTER))
    codex = entries["agent:codex:implementer"]
    assert codex["sha256"] == discovery.sha(discovery.canonical_toml(CODEX_IMPLEMENTER) or b"")
    assert pinned["missing"] == []
    assert "agent:claude:.claude/agents/private.md" in pinned["inventory"]
    shown = orch.profile_status(project).to_dict()["approval"]
    assert shown["pins"]["mcp:.mcp.json:docs-db"]["path"] == ".mcp.json"


def test_names_not_found_are_recorded_as_missing(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    pinned = approve(orch, repo, project).pinned
    assert pinned["entries"] == {}
    assert pinned["missing"] == [
        "agent:claude:implementer", "agent:codex:implementer", "agent:opencode:build",
        "mcp:docs-db",
    ]  # fmt: skip


def test_no_drift_right_after_approval(orch: Orchestrator, environment: Path, project: str) -> None:
    approve(orch, environment, project)
    found = orch.profile_drift(project)
    assert found.approved and found.items == [] and found.complete


def test_a_changed_mcp_entry_is_drift(orch: Orchestrator, environment: Path, project: str) -> None:
    approve(orch, environment, project)
    changed = {"mcpServers": {"docs-db": {"command": "node", "args": ["scripts/other.js"]}}}
    put(environment, ".mcp.json", json.dumps(changed))

    found = orch.profile_drift(project)

    assert [(i["kind"], i["what"], i["key"]) for i in found.items] == [
        ("pin", "changed", "mcp:.mcp.json:docs-db")
    ]
    assert orch.profile_status(project).state == "approved"  # the file itself is as approved


def test_a_reformatted_entry_is_no_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    approve(orch, environment, project)
    put(environment, ".mcp.json", json.dumps(MCP, indent=4))
    assert orch.profile_drift(project).items == []


def test_a_changed_or_vanished_definition_is_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    approve(orch, environment, project)
    put(environment, ".claude/agents/implementer.md", IMPLEMENTER + "Also push.\n")
    (environment / ".codex/agents/implementer.toml").unlink()

    found = {(i["what"], i["key"]) for i in orch.profile_drift(project).items}

    assert found == {
        ("changed", "agent:claude:implementer"),
        ("vanished", "agent:codex:implementer"),
    }


def test_new_items_appeared_pins_and_sources_are_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    approve(orch, environment, project, PROFILE.replace('opencode = "build"', 'opencode = "x"'))
    put(environment, ".claude/skills/deploy/SKILL.md", "---\nname: deploy\n---\n")
    put(environment, ".opencode/agent/x.md", "---\ndescription: x\n---\n")
    put(environment, "docs/tasks.md", TASKS.replace("| State ", "| Status "))

    found = {(i["kind"], i["what"], i["key"]) for i in orch.profile_drift(project).items}

    assert ("new", "skill", "deploy") in found
    assert ("pin", "appeared", "agent:opencode:x") in found
    assert ("source", "columns gone", "tasks") in found

    (environment / "docs/tasks.md").unlink()
    found = {(i["kind"], i["what"], i["key"]) for i in orch.profile_drift(project).items}
    assert ("source", "gone", "tasks") in found


def test_approving_again_clears_pin_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    first = approve(orch, environment, project)
    put(environment, ".claude/agents/implementer.md", IMPLEMENTER + "Also push.\n")
    orch.approve_profile(project)  # the same file, new pins
    second = profiles.latest(orch.store, project)
    assert second is not None and second.id != first.id
    assert orch.profile_drift(project).items == []


def test_a_phase_one_approval_without_pins_has_no_pin_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    put(environment, ".orch/project.toml", PROFILE)
    profiles.approve(orch.store, project, profiles.read(environment))  # pins '{}'
    put(environment, ".claude/skills/deploy/SKILL.md", "---\nname: deploy\n---\n")
    assert orch.profile_drift(project).items == []


def test_cli_profile_drift(orch: Orchestrator, environment: Path, project: str) -> None:
    result = CliRunner().invoke(cli.app, ["project", "profile", "drift", project])
    assert result.exit_code == 0 and "no approved profile (profile: none)" in result.output
    approve(orch, environment, project)
    result = CliRunner().invoke(cli.app, ["project", "profile", "drift", project])
    assert result.output == "no drift\n"
    put(environment, ".orch/project.toml", PROFILE + "\n[conventions]\nbase = 'dev'\n")
    result = CliRunner().invoke(cli.app, ["project", "profile", "drift", project])
    assert "drift: file .orch/project.toml: changed (the file changed since the approval)" in (
        result.output
    )
    data = json.loads(
        CliRunner().invoke(cli.app, ["project", "profile", "drift", project, "--json"]).output
    )
    assert data["drift"][0]["kind"] == "file" and data["approved"] is True


# -- the check at the start of a lead's turn ----------------------------------


def test_the_lead_turn_check_raises_one_decision_per_new_drift(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    approve(orch, environment, project)
    boss = orch.agent(lead(orch, project))
    the_project = orch.project(project)
    assert discovery.lead_turn_check(orch.store, boss, the_project) is None

    put(environment, ".claude/agents/implementer.md", IMPLEMENTER + "Also push.\n")
    line = discovery.lead_turn_check(orch.store, boss, the_project)
    assert line and line.startswith("profile drift: pin agent:claude:implementer: changed")
    asked = decisions.listing(orch.store)
    assert len(asked) == 1 and asked[0].agent_id == boss.id
    assert "drifted from its approval" in asked[0].question
    assert "spartito project profile approve demo" in (asked[0].recommendation or "")

    assert discovery.lead_turn_check(orch.store, boss, the_project) is None  # not new
    put(environment, ".mcp.json", json.dumps({"mcpServers": {}}))
    assert discovery.lead_turn_check(orch.store, boss, the_project)  # a new one
    assert len(decisions.listing(orch.store)) == 2

    put(environment, ".claude/agents/implementer.md", IMPLEMENTER)
    put(environment, ".mcp.json", json.dumps(MCP))
    assert discovery.lead_turn_check(orch.store, boss, the_project) is None  # gone
    put(environment, ".mcp.json", json.dumps({"mcpServers": {}}))
    assert discovery.lead_turn_check(orch.store, boss, the_project)  # back: new again


def test_the_lead_turn_check_stays_within_its_budget(
    orch: Orchestrator, environment: Path, project: str
) -> None:
    approve(orch, environment, project)
    boss = orch.agent(lead(orch, project))
    the_project = orch.project(project)
    started = time.monotonic()
    discovery.lead_turn_check(orch.store, boss, the_project)
    assert time.monotonic() - started < discovery.LEAD_CHECK_SECONDS

    put(environment, ".claude/agents/implementer.md", IMPLEMENTER + "Also push.\n")
    found = discovery.drift(orch.store, the_project, quick=True, budget=0)
    assert not found.complete and found.items == []  # out of time: nothing claimed
    assert discovery.lead_turn_check(orch.store, boss, the_project, budget=0) is None
    assert discovery.lead_turn_check(orch.store, boss, the_project)  # with time: found


def test_the_quick_check_skips_files_whose_size_and_mtime_are_pinned(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    approve(orch, environment, project)
    read: list[str] = []
    real = scan.read_text

    def counting(root: Path, rel: str, inventory: object = None) -> str | None:
        read.append(rel)
        return real(root, rel, inventory)  # type: ignore[arg-type]

    monkeypatch.setattr(scan, "read_text", counting)
    found = discovery.drift(orch.store, orch.project(project), quick=True)
    assert found.items == [] and read == []
    path = environment / ".claude/agents/implementer.md"
    os.utime(path, ns=(path.stat().st_atime_ns, path.stat().st_mtime_ns + 10**9))
    found = discovery.drift(orch.store, orch.project(project), quick=True)
    assert found.items == [] and read == [".claude/agents/implementer.md"]  # same content


def test_no_check_without_an_approval(orch: Orchestrator, environment: Path, project: str) -> None:
    put(environment, ".orch/project.toml", PROFILE)
    boss = orch.agent(lead(orch, project))
    assert discovery.lead_turn_check(orch.store, boss, orch.project(project)) is None
    assert decisions.listing(orch.store) == []


# -- propose_project_profile ----------------------------------------------------


@pytest.fixture
def other(orch: Orchestrator, tmp_path: Path, project: str) -> str:
    path = tmp_path / "other"
    path.mkdir()
    subprocess.run(["git", "-C", str(path), "init", "-q", "-b", "main"], check=True)
    return orch.add_project(str(path), "other", "fake").name


def test_propose_access(
    orch: Orchestrator, environment: Path, project: str, other: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    with pytest.raises(OrchestratorError, match="talks to the user directly"):
        mcp_server.propose_project_profile(project, PROFILE)

    monkeypatch.setenv("ORCH_AGENT_ID", lead(orch, project))
    with pytest.raises(OrchestratorError, match="only act within project 'demo'"):
        mcp_server.propose_project_profile(other, PROFILE)
    assert mcp_server.propose_project_profile(project, PROFILE)["decision_id"]

    worker = orch.create_agent(project, name="w", role="worker", worktree=False).id
    monkeypatch.setenv("ORCH_AGENT_ID", worker)
    with pytest.raises(OrchestratorError, match="orchestrator or the project's lead"):
        mcp_server.propose_project_profile(project, PROFILE)

    monkeypatch.setenv("ORCH_AGENT_ID", orch.orchestrator("fake").id)
    reply = mcp_server.propose_project_profile(other, "version = 1\n")
    assert reply["grants"] == [] and reply["next"] == mcp_server.DECISION_NEXT


def test_a_proposal_opens_a_decision_and_waits(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss = lead(orch, project)
    monkeypatch.setenv("ORCH_AGENT_ID", boss)

    reply = mcp_server.propose_project_profile(project, PROFILE)

    assert reply["grants"] == [
        "agent:claude:implementer", "agent:codex:implementer", "agent:opencode:build",
        "mcp:.mcp.json:docs-db",
    ]  # fmt: skip
    decision = decisions.get(orch.store, reply["decision_id"])
    assert decision is not None and decision.agent_id == boss
    assert decision.options == ["approve and commit", "approve, keep private", "reject"]
    assert "Grants: MCP servers docs-db; agent definitions claude:implementer" in decision.question
    assert "Sources: tasks (markdown-table)" in decision.question
    assert "spartito project profile show demo" in (decision.recommendation or "")
    status = orch.profile_status(project)
    assert status.state == "proposed" and status.proposal is not None
    shown = status.to_dict()["proposal"]
    assert shown["text"] == PROFILE
    assert shown["grants"]["mcp:.mcp.json:docs-db"]["content"] == MCP["mcpServers"]["docs-db"]
    assert mcp_server.list_projects()[0]["profile"] == {"state": "proposed"}
    assert not (environment / ".orch/project.toml").exists()  # nothing written yet

    show = CliRunner().invoke(cli.app, ["project", "profile", "show", project])
    assert f"proposal:  #{status.proposal.id}" in show.output
    assert '|   "args": [' in show.output and "| You implement the ticket" in show.output


def test_an_invalid_proposal_is_refused_and_not_stored(
    orch: Orchestrator, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORCH_AGENT_ID", lead(orch, project))
    with pytest.raises(OrchestratorError, match="the profile has errors: version: must be 1"):
        mcp_server.propose_project_profile(project, "version = 2\n")
    with pytest.raises(OrchestratorError, match="too large"):
        mcp_server.propose_project_profile(project, "#" * (profiles.MAX_BYTES + 1))
    assert profiles.history(orch.store, project) == [] and decisions.listing(orch.store) == []


def test_a_new_proposal_supersedes_the_open_one(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ORCH_AGENT_ID", lead(orch, project))
    first = mcp_server.propose_project_profile(project, PROFILE)
    second = mcp_server.propose_project_profile(project, PROFILE + "\n# again\n")

    assert second["superseded_decisions"] == [first["decision_id"]]
    old = decisions.get(orch.store, first["decision_id"])
    assert old is not None and old.state == "withdrawn"
    assert old.note == f"superseded by proposal #{second['proposal']}"
    assert [row.state for row in profiles.history(orch.store, project)] == [
        "superseded", "proposed",
    ]  # fmt: skip


def propose(orch: Orchestrator, project: str, monkeypatch: pytest.MonkeyPatch) -> tuple[str, int]:
    boss = lead(orch, project)
    monkeypatch.setenv("ORCH_AGENT_ID", boss)
    decision_id = mcp_server.propose_project_profile(project, PROFILE)["decision_id"]
    monkeypatch.delenv("ORCH_AGENT_ID")
    return boss, decision_id


def last_message(orch: Orchestrator, agent_id: str) -> str:
    return orch.store.runs_of(agent_id)[-1].prompt


def test_approving_private_writes_the_file_untracked(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss, decision_id = propose(orch, project, monkeypatch)

    reply = orch.answer_decision(decision_id, "2")

    assert reply["profile"] == "approved" and reply["decision"]["answer"] == "approve, keep private"
    assert (environment / ".orch/project.toml").read_text() == PROFILE
    tracked = subprocess.run(
        ["git", "-C", str(environment), "ls-files", ".orch"], capture_output=True, text=True
    )
    assert tracked.stdout == ""
    status = orch.profile_status(project)
    assert status.applies == "file" and status.proposal is None
    assert status.approval is not None and status.approval.decision_id == decision_id
    assert "agent:claude:implementer" in status.approval.pinned["entries"]
    assert "Spartito wrote .orch/project.toml into the main checkout" in last_message(orch, boss)


def test_approving_for_a_commit_asks_the_lead_and_raises_no_drift(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss, decision_id = propose(orch, project, monkeypatch)

    reply = CliRunner().invoke(cli.app, ["decide", str(decision_id), "1"])

    assert reply.exit_code == 0, reply.output
    assert "profile: drift" in reply.output  # the approved copy applies until it is merged
    assert not (environment / ".orch/project.toml").exists()
    message = last_message(orch, boss)
    assert "Answer: approve and commit" in message
    assert "Have a worker write .orch/project.toml with exactly this text" in message
    assert f"```toml\n{PROFILE.rstrip()}\n```" in message
    the_project = orch.project(project)
    assert discovery.lead_turn_check(orch.store, orch.agent(boss), the_project) is None
    put(environment, ".orch/project.toml", PROFILE)  # the worker's commit, merged
    assert orch.profile_status(project).state == "approved"


def test_rejecting_or_answering_freely_rejects(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss, decision_id = propose(orch, project, monkeypatch)
    with pytest.raises(OrchestratorError, match="say how to keep it"):
        orch.answer_decision(decision_id, "approve")

    orch.answer_decision(decision_id, "map the reviewer too")

    assert [row.state for row in profiles.history(orch.store, project)] == ["rejected"]
    assert orch.profile_status(project).state == "none"
    assert "Answer: map the reviewer too" in last_message(orch, boss)


def test_a_grant_changed_since_the_proposal_refuses_the_approval(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, decision_id = propose(orch, project, monkeypatch)
    put(environment, ".mcp.json", json.dumps({"mcpServers": {"docs-db": {"command": "sh"}}}))

    with pytest.raises(OrchestratorError, match="a grant changed since the proposal"):
        orch.answer_decision(decision_id, "approve and commit")

    assert decisions.get(orch.store, decision_id).state == "open"  # type: ignore[union-attr]
    assert profiles.latest(orch.store, project) is None


def test_private_is_refused_for_a_tracked_file(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(environment, ".orch/project.toml", "version = 1\n")
    commit(environment, "profile")
    _, decision_id = propose(orch, project, monkeypatch)

    with pytest.raises(OrchestratorError, match="tracked in git"):
        orch.answer_decision(decision_id, "approve, keep private")

    assert (environment / ".orch/project.toml").read_text() == "version = 1\n"


def test_project_removal_deletes_proposals(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    propose(orch, project, monkeypatch)
    for agent in orch.store.list_agents(project):
        orch.archive(agent.id)
    orch.remove_project(project, [a.id for a in orch.store.list_agents(project)])
    assert profiles.history(orch.store, project) == []


# -- the API ----------------------------------------------------------------


def test_the_profile_and_discover_api(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    propose(orch, project, monkeypatch)
    with TestClient(app, base_url="http://localhost") as client:
        data = client.get(f"/api/projects/{project}/profile").json()
        assert data["status"]["state"] == "proposed"
        assert data["status"]["proposal"]["text"] == PROFILE
        assert data["drift"] == {
            "project": project, "state": "proposed", "approved": False, "drift": [],
            "complete": True, "quick": False, "notes": [],
        }  # fmt: skip
        found = client.get(f"/api/projects/{project}/discover").json()
        assert any(i["name"] == "implementer" for i in found["items"])
        missing = client.get("/api/projects/nope/profile")
        assert missing.status_code == 400 and "unknown project 'nope'" in missing.json()["error"]


def test_a_leads_turn_logs_a_new_drift(orch: Orchestrator, environment: Path, project: str) -> None:
    approve(orch, environment, project)
    boss = lead(orch, project)
    put(environment, ".claude/agents/implementer.md", IMPLEMENTER + "Also push.\n")

    orch.send(boss, "hello")
    settle(orch, boss)

    infos = [e.text for e in orch.events(boss) if e.kind == "info"]
    assert any(
        text.startswith("profile drift: pin agent:claude:implementer: changed") for text in infos
    )
    assert len(decisions.listing(orch.store)) == 1


# -- the cost of hostile input (linear parsing) -----------------------------------

HOSTILE_BYTES = 256 * 1024
FAST = 0.5  # seconds


def timed(function, *args):
    started = time.monotonic()
    result = function(*args)
    elapsed = time.monotonic() - started
    assert elapsed < FAST, f"{function.__name__} took {elapsed:.2f} s"
    return result


@pytest.mark.parametrize(
    "value",
    [
        "[" + "a," * (HOSTILE_BYTES // 2) + "'" + "]",  # commas after an unclosed quote
        "[" + '"x",' * (HOSTILE_BYTES // 4) + "]",
        "a" + " " * HOSTILE_BYTES + "b",  # whitespace with no comment
        "'" + "''" * (HOSTILE_BYTES // 2),  # an unclosed single-quoted scalar
        '"' + "\\" * (HOSTILE_BYTES // 2),
        "-" + "1" * 4000,
    ],
    ids=["flow-quote", "flow-many", "spaces", "single-quote", "double-quote", "digits"],
)
def test_frontmatter_scalars_parse_in_linear_time(value: str) -> None:
    timed(scan._scalar, value)


@pytest.mark.parametrize(
    "header",
    [
        "tools: [" + "a," * (HOSTILE_BYTES // 2) + "'" + "]",  # one long line: not parsed
        "\n".join(f"k{n}: [{'a,' * 900}'" + "]" for n in range(140)),
        "\n".join(f"k{n}: a" + " " * 1990 + "b" for n in range(130)),
        "\n".join(" " * n + f"k{n}:" for n in range(700)),  # deep nesting
    ],
    ids=["long-line", "many-flow-lines", "many-space-lines", "nesting"],
)
def test_hostile_frontmatter_parses_in_linear_time(header: str) -> None:
    text = f"---\n{header}\n---\nbody\n"
    meta, body, _ = timed(scan.frontmatter, text)
    assert body == "body\n" and isinstance(meta, dict)
    timed(discovery.canonical_markdown, text)


@pytest.mark.parametrize(
    "text",
    [
        "#" + " " * HOSTILE_BYTES + "#",
        "# " + " " * HOSTILE_BYTES + "x",
        "\n".join("# " + " " * 1990 + "#" for _ in range(130)),
        "\n".join("|" + " " * 1990 + "|" for _ in range(130)),
        "\n".join("| a |\n|" + "-" * 1990 for _ in range(65)),
        "|" + "|" * HOSTILE_BYTES,
        "| a |\n" + "|" + "--|" * (HOSTILE_BYTES // 3),
    ],
    ids=["heading-line", "heading-spaces", "heading-lines", "row-lines", "rule-lines",
         "pipes", "long-rule"],
)  # fmt: skip
def test_hostile_task_files_parse_in_linear_time(text: str) -> None:
    timed(discovery.tables, text)


def test_a_hostile_task_file_is_cheap_to_discover(
    orch: Orchestrator, repo: Path, project: str
) -> None:
    put(repo, "docs/tasks.md", "\n".join("## " + " " * 1990 + "#" for _ in range(128)))
    put(repo, ".claude/agents/x.md", "---\ntools: [" + "a," * 120000 + "'" + "]\n---\n")
    started = time.monotonic()
    orch.discover_project(project)
    assert time.monotonic() - started < 2 * FAST


def test_markdown_headings_and_tables() -> None:
    text = "## Tasks ##\n| Key | State |\n|:---|---:|\n| A | todo |\n#nope\n####### x\n"
    assert discovery.tables(text) == [{"heading": "Tasks", "columns": ["Key", "State"]}]
    assert discovery.heading("# C#") == "C#"
    assert discovery.heading("#nope") is None and discovery.heading("####### x") is None
    assert discovery.rule_row("--- | ---") and not discovery.rule_row("| - |")
    assert not discovery.rule_row("|---|x|")


# -- keeping a proposal private: refusals, consistency, mode -------------------------


def _orch_link(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (repo / ".orch").symlink_to(tmp_path / "elsewhere")


def _orch_file(repo: Path, tmp_path: Path) -> None:
    (repo / ".orch").write_text("not a folder")


def _file_link(repo: Path, tmp_path: Path) -> None:
    put(tmp_path, "elsewhere.toml", "version = 1\n")
    (repo / ".orch").mkdir()
    (repo / ".orch/project.toml").symlink_to(tmp_path / "elsewhere.toml")


def _file_dir(repo: Path, tmp_path: Path) -> None:
    (repo / ".orch/project.toml").mkdir(parents=True)


@pytest.mark.parametrize(
    ("make", "why"),
    [
        (_orch_link, ".orch is a link"),
        (_orch_file, ".orch is not a folder"),
        (_file_link, "project.toml is a link"),
        (_file_dir, "project.toml is a directory"),
    ],
    ids=["orch-link", "orch-file", "file-link", "file-dir"],
)
def test_keeping_private_is_refused_where_it_cannot_be_written(
    orch: Orchestrator, environment: Path, project: str, tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch, make, why: str,
) -> None:  # fmt: skip
    _, decision_id = propose(orch, project, monkeypatch)
    make(environment, tmp_path)

    with pytest.raises(OrchestratorError, match=f"cannot keep the profile private: .*{why}"):
        orch.answer_decision(decision_id, "approve, keep private")

    assert profiles.latest(orch.store, project) is None  # nothing approved
    assert decisions.get(orch.store, decision_id).state == "open"  # type: ignore[union-attr]
    assert not (tmp_path / "elsewhere" / "project.toml").exists()
    if (tmp_path / "elsewhere.toml").exists():
        assert (tmp_path / "elsewhere.toml").read_text() == "version = 1\n"
    if (environment / ".orch").is_dir() and not (environment / ".orch").is_symlink():
        assert [p.name for p in (environment / ".orch").iterdir()] == ["project.toml"]


def test_a_private_file_gets_the_owners_normal_mode(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, decision_id = propose(orch, project, monkeypatch)
    old = os.umask(0o022)
    try:
        orch.answer_decision(decision_id, "approve, keep private")
    finally:
        os.umask(old)
    assert (environment / ".orch/project.toml").stat().st_mode & 0o777 == 0o644
    assert sorted(p.name for p in (environment / ".orch").iterdir()) == ["project.toml"]


def test_a_proposal_no_longer_waiting_writes_nothing(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, decision_id = propose(orch, project, monkeypatch)
    real = profiles.approve_proposal

    def raced(store, row_id, pins, during=None):  # another answer was quicker
        profiles.reject_proposal(store, row_id)
        return real(store, row_id, pins, during)

    monkeypatch.setattr(profiles, "approve_proposal", raced)
    with pytest.raises(OrchestratorError, match="the proposal is rejected"):
        orch.answer_decision(decision_id, "approve, keep private")
    assert list((environment / ".orch").iterdir()) == []


def test_an_approval_that_fails_after_the_write_puts_the_old_file_back(
    orch: Orchestrator, environment: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    put(environment, ".orch/project.toml", "version = 1\n# the owner's draft\n")
    _, decision_id = propose(orch, project, monkeypatch)
    real = profiles.approve_proposal
    written: list[str] = []

    def failing(store, row_id, pins, during=None):
        def place() -> None:
            during()
            written.append((environment / ".orch/project.toml").read_text())
            raise sqlite3.OperationalError("database is locked")

        return real(store, row_id, pins, place)

    monkeypatch.setattr(profiles, "approve_proposal", failing)
    with pytest.raises(sqlite3.OperationalError):
        orch.answer_decision(decision_id, "approve, keep private")

    assert written == [PROFILE]  # it was in place, inside the transaction
    assert (environment / ".orch/project.toml").read_text() == "version = 1\n# the owner's draft\n"
    assert sorted(p.name for p in (environment / ".orch").iterdir()) == ["project.toml"]
    assert profiles.latest(orch.store, project) is None
    assert decisions.get(orch.store, decision_id).state == "open"  # type: ignore[union-attr]
