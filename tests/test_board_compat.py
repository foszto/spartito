"""The task-board batch keeps what was there: the default `list_board` reply, the MCP tool
listing a lead pays for in every turn, and the actor each change is made by."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from typing import Any

import anyio
import pytest
from test_notifications import lead

from orchestrator import board, mcp_server
from orchestrator.service import ORCHESTRATOR_ID, Orchestrator, OrchestratorError

# Measured on master before the batch: the JSON of every tool in the listing (name,
# description, inputSchema, outputSchema), summed.
MASTER_LISTING_CHARS = 15342
# What the orchestrator (and the interactive session) sees beyond a lead, as listed:
# dispatch_board (355), and since the provider choice add_project (634), ask_project_lead
# (889) and set_project_provider (317); 1727 of them are descriptions and input schemas.
# Then remove_project (428), 364 of them its description and input schema.
ORCHESTRATOR_EXTRA_CHARS = 355 + 634 + 889 + 317 + 428
ORCHESTRATOR_TEXT_CHARS = 1730 + 364
# What every agent, a lead too, pays beyond master's listing: per tool, the new optional
# parameters (without title and default) and their words in the description; a new tool
# whole, without output schema and titles.
LEAD_EXTRA_CHARS: dict[str, int] = {}
LEAD_EXTRA_CHARS["list_board"] = 64  # P3: `live`
# 140 until the capabilities (6 left), raised by what they need beyond that (164 - 6), and
# by what withdrawing others' decisions (11) and deleting a board item (258) need.
LEAD_EXTRA_BUDGET = 298 + 11 + 258
LEAD_EXTRA_CHARS["request_decision"] = 64  # P5: `item`
LEAD_EXTRA_CHARS["spawn_agent"] = 6  # provider choice: the role's default
LEAD_EXTRA_CHARS["spawn_agent"] += 94  # `capabilities`, and how to add and drop one
LEAD_EXTRA_CHARS["send_message"] = 70  # `capabilities`, and that it stays
LEAD_EXTRA_CHARS["withdraw_decision"] = 11  # whose decisions a lead withdraws
LEAD_EXTRA_CHARS["delete_board_item"] = 258  # the whole tool, as listed
# Project profiles: get_project_profile whole, as listed (254), and list_projects' word on the
# profile in each project (19).
LEAD_EXTRA_BUDGET += 254 + 19
LEAD_EXTRA_CHARS["get_project_profile"] = 254
LEAD_EXTRA_CHARS["list_projects"] = 19
# Discovery: propose_project_profile whole, as listed (331).
LEAD_EXTRA_BUDGET += 331
LEAD_EXTRA_CHARS["propose_project_profile"] = 331
# Project-bound workers: spawn_agent's `branch`, and that a mapped role answers in prose (189).
LEAD_EXTRA_BUDGET += 189
LEAD_EXTRA_CHARS["spawn_agent"] += 189
# Task sources: sync_board whole, as listed (249).
LEAD_EXTRA_BUDGET += 249
LEAD_EXTRA_CHARS["sync_board"] = 249
# Resolving a sync conflict: update_board_item's `resolve` and its words (122).
LEAD_EXTRA_BUDGET += 122
LEAD_EXTRA_CHARS["update_board_item"] = 122
# Master's add_project and ask_project_lead as listed (560 + 712): only the orchestrator gets
# them since the provider choice (they always refused other agents). Taken off master's
# listing, not off what is new: the budget above still limits what every agent pays.
LEAD_DROPPED_CHARS = 560 + 712
LEAD_BASE_CHARS = MASTER_LISTING_CHARS - LEAD_DROPPED_CHARS


def seed(orch: Orchestrator, project: str) -> None:
    orch.add_board_item(project, "Login page", "with OAuth\nand tests ✓ " + "d" * 300)
    orch.add_board_item(project, "Fix CI", state="ready")
    orch.add_board_item(project, "Search " + "t" * 150, "", "in_progress", None, "orch/search")
    orch.add_board_item(project, "Ship it", "done long ago", "done")
    orch.add_board_item(project, "Ünïcode “quotes”", state="ready")


# The replies of master's list_board for `seed`, byte for byte.
GOLDEN_ALL = (
    '{"project": "demo", "counts": {"in_progress": 1, "ready": 2, "idea": 1, "done": 1},'
    ' "items": [{"id": 3, "state": "in_progress", "title": "Search '
    + "t"
    * 92
    + '\\u2026", "branch": "orch/search"}, {"id": 2, "state": "ready", "title": "Fix CI"},'
    ' {"id": 5, "state": "ready", "title": "\\u00dcn\\u00efcode \\u201cquotes\\u201d"},'
    ' {"id": 1, "state": "idea", "title": "Login page", "description": "with OAuth\\nand tests'
    " \\u2713 " + "d" * 136 + '\\u2026"}, {"id": 4, "state": "done", "title": "Ship it",'
    ' "description": "done long ago"}]}'
)
GOLDEN_READY = (
    '{"project": "demo", "counts": {"ready": 2}, "items": [{"id": 2, "state": "ready",'
    ' "title": "Fix CI"}, {"id": 5, "state": "ready", "title":'
    ' "\\u00dcn\\u00efcode \\u201cquotes\\u201d"}]}'
)
GOLDEN_FULL_SHA256 = "aced286cac1dbe7b845a6ef153c028ab7d87fbac428e104fe473d3662ef1cff7"
GOLDEN_FULL_TAIL = '"note": "26 not shown (idea 25, done 1); state= lists one state"}'


def test_the_default_list_board_reply_is_unchanged(orch: Orchestrator, repo) -> None:
    project = orch.add_project(str(repo), "demo", "fake").name
    seed(orch, project)

    assert json.dumps(mcp_server.list_board(project)) == GOLDEN_ALL
    assert json.dumps(mcp_server.list_board(project, "ready")) == GOLDEN_READY
    for n in range(40):
        orch.add_board_item(project, f"idea {n} " + "t" * 190, "d" * 4000)
    full = json.dumps(mcp_server.list_board(project))
    assert full.endswith(GOLDEN_FULL_TAIL)
    assert hashlib.sha256(full.encode()).hexdigest() == GOLDEN_FULL_SHA256


def listing() -> list[dict[str, Any]]:
    tools = anyio.run(mcp_server.server.list_tools)
    return [tool.model_dump(by_alias=True, exclude_none=True) for tool in tools]


def removed_for(agent_id: str | None, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The tools `main` takes away for a caller (the server is not run)."""
    removed: list[str] = []
    monkeypatch.setattr(mcp_server.server, "run", lambda *args, **kwargs: None)
    monkeypatch.setattr(mcp_server.server, "remove_tool", removed.append)
    if agent_id:
        monkeypatch.setenv("ORCH_AGENT_ID", agent_id)
    else:
        monkeypatch.delenv("ORCH_AGENT_ID", raising=False)
    mcp_server.main()
    return removed


def chars(tools: list[dict[str, Any]]) -> int:
    return sum(len(json.dumps(tool)) for tool in tools)


@pytest.mark.parametrize(
    ("caller", "extra"),
    [("lead-1234", 0), ("w-5678", 0), ("orchestrator", ORCHESTRATOR_EXTRA_CHARS)],
)
def test_the_tool_listing_costs_a_lead_only_its_budget(
    caller: str, extra: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    removed = removed_for(caller, monkeypatch)
    seen = [tool for tool in listing() if tool["name"] not in removed]
    lead_extra = sum(LEAD_EXTRA_CHARS.values())
    assert lead_extra <= LEAD_EXTRA_BUDGET
    assert chars(seen) <= LEAD_BASE_CHARS + lead_extra + extra
    if not extra:
        assert chars(seen) == LEAD_BASE_CHARS + lead_extra
        assert removed == list(mcp_server.ORCHESTRATOR_TOOLS)
    else:
        assert removed == []
        only = [tool for tool in seen if tool["name"] in mcp_server.ORCHESTRATOR_TOOLS]
        text = sum(len(t["description"]) + len(json.dumps(t["inputSchema"])) for t in only)
        listed = [tool for tool in only if tool["name"] in ("dispatch_board", "remove_project")]
        assert text <= ORCHESTRATOR_TEXT_CHARS and all("outputSchema" not in t for t in listed)


def test_the_interactive_session_sees_what_the_orchestrator_sees(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert removed_for(None, monkeypatch) == removed_for("orchestrator", monkeypatch)


# -- who makes a change --------------------------------------------------------


@pytest.fixture
def actors(monkeypatch: pytest.MonkeyPatch) -> list[board.Actor]:
    """The actor of every board.add/update call, in order."""
    seen: list[board.Actor] = []
    for name in ("add", "update"):
        original = getattr(board, name)

        def spy(*args: Any, original: Callable = original, **kwargs: Any) -> Any:
            seen.append(kwargs.get("actor", args[-1]))
            return original(*args, **kwargs)

        monkeypatch.setattr(board, name, spy)
    return seen


def test_the_owner_and_agents_are_told_apart(
    orch: Orchestrator, project: str, actors: list[board.Actor], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = orch.add_board_item(project, "by the owner")
    orch.update_board_item(item.id, {"state": "ready"})
    lead_id = lead(orch, project)
    monkeypatch.setenv("ORCH_AGENT_ID", lead_id)
    added = mcp_server.add_board_item(project, "by the lead")
    mcp_server.update_board_item(added["id"], state="done")
    monkeypatch.delenv("ORCH_AGENT_ID")
    mcp_server.update_board_item(added["id"], title="by the chat session")

    agent = board.Actor(board.AGENT_KIND, lead_id)
    chat = board.Actor(board.AGENT_KIND, None)
    assert actors == [board.OWNER, board.OWNER, agent, agent, chat]
    assert board.Actor("owner", None) == board.OWNER


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> list[tuple]:
    """The calls of board.record, record_gap and link_run, in order (they keep nothing)."""
    monkeypatch.setattr(Orchestrator, "_launch", lambda self, run: None)
    seen: list[tuple] = []

    def record(conn, item_id, actor, action, changes, stamp, run_id=None) -> None:
        assert actor == board.OWNER and stamp
        seen.append((item_id, action, changes, run_id))

    monkeypatch.setattr(board, "record", record)
    monkeypatch.setattr(board, "record_gap", lambda conn, *args: seen.append(("gap", *args)))
    monkeypatch.setattr(board, "link_run", lambda conn, *args: seen.append(("run", *args)))
    return seen


def test_every_change_reaches_the_record_hook(
    orch: Orchestrator, project: str, hooks: list[tuple]
) -> None:
    first = orch.add_board_item(project, "first", "d")
    added = orch.add_board_item(project, "second")
    second = added.id
    orch.update_board_item(first.id, {"description": "e", "title": "1st"})
    edited = orch.board_item(first.id).updated_at
    orch.update_board_item(first.id, {"state": "ready"})
    readied = orch.board_item(first.id).updated_at
    orch.update_board_item(second, {"state": "ready"})
    second_readied = orch.board_item(second).updated_at
    orch.move_board_item(second, "up")
    orch.move_board_item(second, "up")  # at the top already: no change
    result = orch.dispatch_board(project, [first.id])
    lead_id, run_id = result["agent_id"], result["run_id"]
    stamp = orch.board_item(first.id).updated_at

    assert hooks == [
        (first.id, "add", {"state": [None, "idea"]}, None),
        (second, "add", {"state": [None, "idea"]}, None),
        ("gap", first.id, first.updated_at),
        (first.id, "edit", {"title": ["first", "1st"], "description": "changed"}, None),
        ("gap", first.id, edited),
        (first.id, "state", {"state": ["idea", "ready"]}, None),
        ("gap", second, added.updated_at),
        (second, "state", {"state": ["idea", "ready"]}, None),
        ("gap", second, second_readied),
        (second, "move", {"position": [1, 0]}, None),
        ("gap", first.id, readied),
        (first.id, "dispatch", {"state": ["ready", "in_progress"], "agent_id": [None, lead_id]}, None),
        ("run", [first.id], stamp, run_id),
    ]  # fmt: skip


def test_a_change_that_changes_nothing_writes_nothing(
    orch: Orchestrator, project: str, hooks: list[tuple]
) -> None:
    item = orch.add_board_item(project, "same", "text", state="ready")
    hooks.clear()

    same = orch.update_board_item(
        item.id, {"title": "same", "description": "text", "state": "ready"}
    )

    assert same == item and hooks == []
    assert orch.update_board_item(item.id, {"agent_id": "", "branch": ""}) == item


def test_a_failed_dispatch_records_its_restore(
    orch: Orchestrator, project: str, hooks: list[tuple], monkeypatch: pytest.MonkeyPatch
) -> None:
    item = orch.add_board_item(project, "x", state="ready")
    lead_id = lead(orch, project)
    hooks.clear()

    def broken(*args: Any, **kwargs: Any) -> None:
        raise RuntimeError("cannot send")

    monkeypatch.setattr(orch, "send", broken)
    with pytest.raises(RuntimeError, match="cannot send"):
        orch.dispatch_board(project)

    claimed = {"state": ["ready", "in_progress"], "agent_id": [None, lead_id]}
    restored = {"state": ["in_progress", "ready"], "agent_id": [lead_id, None]}
    assert hooks == [
        ("gap", item.id, item.updated_at),
        (item.id, "dispatch", claimed, None),
        (item.id, "restore", restored, None),
    ]
    assert orch.board_item(item.id) == item  # as it was, updated_at too


def test_an_agents_dispatch_comes_from_that_agent(
    orch: Orchestrator, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Orchestrator, "_launch", lambda self, run: None)
    orch.add_board_item(project, "x", state="ready")
    old_lead = lead(orch, project)  # made before the orchestrator agent: adopted
    orch.orchestrator()

    actor = board.Actor(board.AGENT_KIND, ORCHESTRATOR_ID)
    result = orch.dispatch_board(project, actor=actor)

    assert result["agent_id"] == old_lead
    assert orch.agent(old_lead).parent_id == ORCHESTRATOR_ID
    assert orch.store.meta(result["run_id"]).sender == ORCHESTRATOR_ID
    assert "dispatched by orchestrator:" in orch.store.runs_of(old_lead)[0].prompt


@pytest.mark.parametrize("item_id", [2**63, -(2**63) - 1, 10**30])
def test_an_id_beyond_sqlites_range_is_an_unknown_item(
    orch: Orchestrator, project: str, item_id: int
) -> None:
    for call in (
        lambda: orch.board_item(item_id),
        lambda: orch.update_board_item(item_id, {"title": "x"}),
        lambda: orch.move_board_item(item_id, "up"),
    ):
        with pytest.raises(OrchestratorError, match=f"no board item #{item_id}"):
            call()
