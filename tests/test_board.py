"""The task board of each project (board.py): storage, MCP tools, CLI, API and dispatch."""

from __future__ import annotations

import json
import sqlite3
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from starlette.testclient import TestClient
from test_notifications import lead, settle
from test_store import OLD_RUN_COLUMNS, OLD_SCHEMA, columns
from typer.testing import CliRunner

from orchestrator import board, cli, mcp_server
from orchestrator.service import ORCHESTRATOR_ID, Orchestrator, OrchestratorError
from orchestrator.store import Store
from orchestrator.web.app import app

ORIGIN = {"origin": "http://localhost"}


@pytest.fixture
def as_agent(monkeypatch: pytest.MonkeyPatch) -> Callable[[str | None], None]:
    """Make the MCP tools act for an agent (None: the interactive session)."""

    def act(agent_id: str | None) -> None:
        if agent_id:
            monkeypatch.setenv("ORCH_AGENT_ID", agent_id)
        else:
            monkeypatch.delenv("ORCH_AGENT_ID", raising=False)

    return act


@pytest.fixture
def other(orch: Orchestrator, tmp_path: Path, repo: Path) -> str:
    """A second project (a second repository)."""
    second = tmp_path / "second"
    second.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(second)], check=True)
    subprocess.run(
        ["git", "-C", str(second), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "init"],
        check=True,
    )  # fmt: skip
    return orch.add_project(str(second), "other", "fake").name


def titles(orch: Orchestrator, project: str, state: str) -> list[str]:
    return [item.title for item in orch.board_items(project, state)]


def messages(orch: Orchestrator, agent_id: str) -> list[str]:
    return [run.prompt for run in orch.store.runs_of(agent_id)]


# -- storage and service -----------------------------------------------------


def test_add_edit_and_list_in_order(orch: Orchestrator, project: str) -> None:
    first = orch.add_board_item(project, "  Login page ", "with OAuth")
    second = orch.add_board_item(project, "Search")
    ready = orch.add_board_item(project, "Fix CI", state="ready")

    assert (first.title, first.description, first.state) == ("Login page", "with OAuth", "idea")
    assert (first.position, second.position, ready.position) == (0, 1, 0)
    assert first.created_at and first.updated_at == first.created_at
    assert [i.id for i in orch.board_items(project)] == [first.id, second.id, ready.id]
    assert titles(orch, project, "idea") == ["Login page", "Search"]

    edited = orch.update_board_item(first.id, {"title": "Login", "description": ""})
    assert (edited.title, edited.description, edited.state) == ("Login", "", "idea")
    assert edited.position == 0


def test_a_state_change_goes_to_the_end_of_the_new_state(orch: Orchestrator, project: str) -> None:
    a = orch.add_board_item(project, "a", state="ready")
    b = orch.add_board_item(project, "b", state="ready")
    c = orch.add_board_item(project, "c")

    moved = orch.update_board_item(c.id, {"state": "ready"})
    assert moved.state == "ready" and moved.position == 2
    assert titles(orch, project, "ready") == ["a", "b", "c"]
    back = orch.update_board_item(a.id, {"state": "idea"})
    assert back.position == 0 and titles(orch, project, "idea") == ["a"]
    same = orch.update_board_item(b.id, {"state": "ready", "title": "B"})
    assert same.position == b.position  # no change of state: stays where it is


def test_move_up_and_down_within_a_state(orch: Orchestrator, project: str) -> None:
    a, b, c = (orch.add_board_item(project, name) for name in "abc")
    orch.add_board_item(project, "elsewhere", state="ready")

    orch.move_board_item(c.id, "up")
    assert titles(orch, project, "idea") == ["a", "c", "b"]
    orch.move_board_item(a.id, "down")
    assert titles(orch, project, "idea") == ["c", "a", "b"]
    orch.move_board_item(c.id, "up")  # at the top: nothing changes
    orch.move_board_item(b.id, "down")  # at the bottom: nothing changes
    assert titles(orch, project, "idea") == ["c", "a", "b"]
    assert titles(orch, project, "ready") == ["elsewhere"]
    with pytest.raises(OrchestratorError, match="'up' or 'down'"):
        orch.move_board_item(a.id, "sideways")


def test_moves_after_state_changes_and_equal_positions(orch: Orchestrator, project: str) -> None:
    a, b, c = (orch.add_board_item(project, name) for name in "abc")
    orch.update_board_item(b.id, {"state": "done"})  # leaves a gap
    with orch.store.connection() as conn:  # a tie, as a restored dispatch could leave
        conn.execute("UPDATE board_items SET position = 0 WHERE id = ?", (c.id,))
    assert titles(orch, project, "idea") == ["a", "c"]
    orch.move_board_item(c.id, "up")
    assert titles(orch, project, "idea") == ["c", "a"]
    assert [i.position for i in orch.board_items(project, "idea")] == [0, 1]


def test_unknown_project_state_item_and_bad_fields_are_refused(
    orch: Orchestrator, project: str, other: str
) -> None:
    with pytest.raises(OrchestratorError, match="unknown project 'nope'"):
        orch.add_board_item("nope", "x")
    with pytest.raises(OrchestratorError, match="unknown project"):
        orch.board_items("nope")
    with pytest.raises(OrchestratorError, match="unknown state 'started'"):
        orch.add_board_item(project, "x", state="started")
    with pytest.raises(OrchestratorError, match="unknown state"):
        orch.board_items(project, "started")
    with pytest.raises(OrchestratorError, match="title must not be empty"):
        orch.add_board_item(project, "  ")
    with pytest.raises(OrchestratorError, match="too long"):
        orch.add_board_item(project, "x" * (board.TITLE_CHARS + 1))
    item = orch.add_board_item(project, "x")
    with pytest.raises(OrchestratorError, match="unknown state"):
        orch.update_board_item(item.id, {"state": "started"})
    with pytest.raises(OrchestratorError, match="no board item #999"):
        orch.update_board_item(999, {"title": "y"})
    with pytest.raises(OrchestratorError, match="unknown fields: position"):
        orch.update_board_item(item.id, {"position": 5})
    stranger = lead(orch, other)
    with pytest.raises(OrchestratorError, match=f"no agent '{stranger}' in project '{project}'"):
        orch.update_board_item(item.id, {"agent_id": stranger})
    assert orch.board_item(item.id).title == "x" and orch.board_item(item.id).agent_id is None


def test_a_removed_projects_items_are_deleted(
    orch: Orchestrator, project: str, other: str, repo: Path
) -> None:
    gone = orch.add_board_item(project, "x")
    kept = orch.add_board_item(other, "y")
    result = orch.remove_project(project)
    assert result["board_items"] == [gone.id] and orch.board_items() == [kept]
    orch.add_project(str(repo), project, "fake")
    assert orch.board_items(project) == [] and row_counts(orch, gone.id) == dict.fromkeys(TABLES, 0)


def test_items_of_a_project_removed_by_an_older_version_are_kept_but_not_listed(
    orch: Orchestrator, project: str, repo: Path
) -> None:
    item = orch.add_board_item(project, "x")
    orch.store.delete_project(project)  # what older code did: the items stayed
    assert orch.board_items() == []
    orch.add_project(str(repo), project, "fake")
    assert orch.board_items() == [item]


# -- deleting an item -----------------------------------------------------------

TABLES = ("board_items", *board.ITEM_TABLES)


def row_counts(orch: Orchestrator, item_id: int) -> dict[str, int]:
    """The rows each board table holds of the item."""
    with orch.store.connection() as conn:
        return {
            table: conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE {'id' if table == 'board_items' else 'item_id'} = ?",
                (item_id,),
            ).fetchone()[0]
            for table in TABLES
        }


def with_everything(orch: Orchestrator, project: str, title: str) -> int:
    """An item with a row in every table keyed to it: history, source, blocker, git cache."""
    lead_id = lead(orch, project, name=f"lead-{title}")
    orch.store.add_event(7, lead_id, "text", title)
    event_id = orch.store.events(lead_id)[-1].id
    item = orch.add_item_from_message(lead_id, event_id)
    decision = orch.request_decision(lead_id, "which way?")
    orch.link_decision(item.id, decision.id)
    row = dict.fromkeys(orch.store.BOARD_GIT_COLUMNS)
    row.update(item_id=item.id, branch="feat", base="main", ahead_in_base=0, merged=0)
    orch.store.save_board_git({**row, "checked_at": "2000"})
    with orch.store.connection() as conn:  # what sync established (sources/mirror.py)
        conn.execute(
            "INSERT INTO board_mirror (item_id, applied, updated_at) VALUES (?, '{}', '2000')",
            (item.id,),
        )
    return item.id


def test_deleting_an_item_deletes_every_row_kept_about_it(orch: Orchestrator, project: str) -> None:
    doomed = with_everything(orch, project, "doomed")
    kept = with_everything(orch, project, "kept")
    assert row_counts(orch, doomed) == dict.fromkeys(TABLES, 1) | {"board_history": 2}

    deleted = orch.delete_board_item(doomed)

    assert deleted.id == doomed and deleted.title == "doomed"
    assert row_counts(orch, doomed) == dict.fromkeys(TABLES, 0)
    assert row_counts(orch, kept) == dict.fromkeys(TABLES, 1) | {"board_history": 2}
    assert [item.id for item in orch.board_items(project)] == [kept]
    assert len(orch.list_decisions()) == 2  # the decisions themselves stay
    with pytest.raises(OrchestratorError, match=f"no board item #{doomed}"):
        orch.delete_board_item(doomed)
    with pytest.raises(OrchestratorError, match="no board item #"):
        orch.delete_board_item(2**70)


def test_mcp_deletes_an_item_and_a_lead_only_its_own_projects(
    orch: Orchestrator, project: str, other: str, as_agent: Callable
) -> None:
    lead_id = lead(orch, project, parent=None)
    mine = orch.add_board_item(project, "mine")
    foreign = orch.add_board_item(other, "theirs")
    as_agent(lead_id)

    with pytest.raises(OrchestratorError, match=f"only act within project '{project}'"):
        mcp_server.delete_board_item(foreign.id)
    assert mcp_server.delete_board_item(mine.id) == {
        "deleted": mine.id,
        "project": project,
        "title": "mine",
    }
    with pytest.raises(OrchestratorError, match=f"no board item #{mine.id}"):
        mcp_server.delete_board_item(mine.id)
    as_agent(None)
    assert mcp_server.delete_board_item(foreign.id)["deleted"] == foreign.id
    assert orch.board_items() == []


def test_cli_deletes_an_item_after_asking(orch: Orchestrator, project: str) -> None:
    item = orch.add_board_item(project, "Login page")
    runner = CliRunner()

    declined = runner.invoke(cli.app, ["board", "rm", str(item.id)], input="n\n")
    assert declined.exit_code == 1 and orch.board_item(item.id) == item
    assert f"Delete #{item.id} 'Login page' from {project}?" in declined.output
    asked = runner.invoke(cli.app, ["board", "rm", str(item.id)], input="y\n")
    assert asked.exit_code == 0 and f"#{item.id} deleted from {project}" in asked.output
    again = runner.invoke(cli.app, ["board", "rm", "--yes", str(item.id)])
    assert again.exit_code == 1 and f"no board item #{item.id}" in again.output
    other = orch.add_board_item(project, "x")
    assert runner.invoke(cli.app, ["board", "rm", "-y", str(other.id)]).exit_code == 0
    assert orch.board_items() == []


def test_api_deletes_an_item(orch: Orchestrator, project: str) -> None:
    client = TestClient(app, base_url="http://localhost")
    item = orch.add_board_item(project, "x", state="ready")

    deleted = client.post(f"/api/board/{item.id}/delete", json={}, headers=ORIGIN)
    again = client.post(f"/api/board/{item.id}/delete", json={}, headers=ORIGIN)
    foreign = client.post(f"/api/board/{item.id}/delete", json={}, headers={"origin": "http://x"})

    assert deleted.status_code == 200 and deleted.json()["deleted"]["title"] == "x"
    assert again.status_code == 400 and "no board item" in again.json()["error"]
    assert foreign.status_code == 403
    assert client.get("/api/board/view").json()["items"] == []


def test_links_to_an_agent_and_a_branch_are_set_and_cleared(
    orch: Orchestrator, project: str
) -> None:
    lead_id = lead(orch, project)
    item = orch.add_board_item(project, "x")

    linked = orch.update_board_item(item.id, {"agent_id": lead_id, "branch": "orch/x-1"})
    assert (linked.agent_id, linked.branch) == (lead_id, "orch/x-1")
    cleared = orch.update_board_item(item.id, {"agent_id": "", "branch": ""})
    assert (cleared.agent_id, cleared.branch) == (None, None)


def test_an_item_is_added_with_its_links_or_not_at_all(orch: Orchestrator, project: str) -> None:
    lead_id = lead(orch, project)
    item = orch.add_board_item(project, "x", "", "ready", lead_id, "orch/x")
    assert (item.agent_id, item.branch, item.state) == (lead_id, "orch/x", "ready")
    with pytest.raises(OrchestratorError, match="no agent 'lead-typo'"):
        orch.add_board_item(project, "y", agent_id="lead-typo")
    with pytest.raises(OrchestratorError, match="branch is too long"):
        orch.add_board_item(project, "y", branch="b" * 201)
    assert [i.id for i in orch.board_items(project)] == [item.id]


def test_an_old_database_opens_with_the_board_table(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:
        conn.executescript(OLD_SCHEMA)
    conn.close()

    store = Store(path)
    item = board.add(store, "p", "Keep it", "on the board")

    assert board.listing(store) == [item] and item.project == "p"
    assert "board_items" in {
        row[0] for row in sqlite3.connect(path).execute("SELECT name FROM sqlite_master")
    }
    assert columns(path, "runs") == OLD_RUN_COLUMNS  # older code still reads its runs
    Store(path)  # opening it again changes nothing
    assert board.listing(store) == [item]


# -- MCP tools ---------------------------------------------------------------


def test_mcp_tools_add_list_and_update(orch: Orchestrator, project: str) -> None:
    added = mcp_server.add_board_item(project, "Login page", "x" * 500)
    assert added == {"id": added["id"], "project": project, "state": "idea"}
    mcp_server.add_board_item(project, "Fix CI", state="ready")

    listed = mcp_server.list_board(project)
    assert listed["project"] == project and listed["counts"] == {"ready": 1, "idea": 1}
    second, first = listed["items"]  # ready before idea
    assert first["id"] == added["id"] and first["state"] == "idea"
    assert first["description"] == "x" * 159 + "…" and "note" not in listed
    assert second == {"id": second["id"], "state": "ready", "title": "Fix CI"}
    assert mcp_server.list_board(project, "ready")["items"] == [second]

    lead_id = lead(orch, project)
    updated = mcp_server.update_board_item(added["id"], state="in_progress", agent=lead_id)
    assert updated["state"] == "in_progress" and updated["agent_id"] == lead_id
    assert mcp_server.update_board_item(added["id"], agent="")["state"] == "in_progress"
    assert "agent_id" not in mcp_server.list_board(project, "in_progress")["items"][0]
    with pytest.raises(OrchestratorError, match="nothing to change"):
        mcp_server.update_board_item(added["id"])


def test_list_board_is_short_and_shows_the_active_work_first(
    orch: Orchestrator, project: str
) -> None:
    for n in range(60):
        orch.add_board_item(project, f"idea {n} " + "t" * 190, "d" * 4000)
    for n in range(3):
        orch.add_board_item(project, f"done {n}", state="done")
    going = [
        orch.add_board_item(project, f"going {n}", "x" * 4000, "in_progress") for n in range(5)
    ]
    ready = orch.add_board_item(project, "next up", state="ready")

    reply = mcp_server.list_board(project)
    assert len(json.dumps(reply)) <= mcp_server.LOG_CHARS
    assert reply["counts"] == {"in_progress": 5, "ready": 1, "idea": 60, "done": 3}
    shown = [item["id"] for item in reply["items"]]
    assert shown[:6] == [item.id for item in going] + [ready.id]
    assert all(len(item.get("title", "")) <= 100 for item in reply["items"])
    hidden = 69 - len(shown)
    ideas = 60 - (len(shown) - 6)
    assert reply["note"] == f"{hidden} not shown (idea {ideas}, done 3); state= lists one state"
    done = mcp_server.list_board(project, "done")
    assert [item["title"] for item in done["items"]] == ["done 0", "done 1", "done 2"]
    assert "note" not in done


def test_a_lead_is_confined_to_its_own_project(
    orch: Orchestrator, project: str, other: str, as_agent: Callable
) -> None:
    lead_id = lead(orch, project, parent=None)
    foreign = orch.add_board_item(other, "theirs")
    as_agent(lead_id)

    own = mcp_server.add_board_item(project, "mine")
    assert mcp_server.list_board(project)["items"][0]["id"] == own["id"]
    with pytest.raises(OrchestratorError, match=f"only act within project '{project}'"):
        mcp_server.list_board(other)
    with pytest.raises(OrchestratorError, match="only act within"):
        mcp_server.add_board_item(other, "sneaky")
    with pytest.raises(OrchestratorError, match="only act within"):
        mcp_server.update_board_item(foreign.id, state="done")
    as_agent(None)
    assert orch.board_item(foreign.id).state == "idea"
    assert titles(orch, other, "idea") == ["theirs"]


def test_the_orchestrator_names_the_project(
    orch: Orchestrator, project: str, as_agent: Callable
) -> None:
    orch.orchestrator()
    as_agent(ORCHESTRATOR_ID)
    with pytest.raises(OrchestratorError, match="project is required"):
        mcp_server.list_board("")
    assert mcp_server.add_board_item(project, "an idea")["project"] == project


# -- dispatch ----------------------------------------------------------------


def test_dispatch_sends_the_ready_items_to_the_lead_in_one_message(
    orch: Orchestrator, project: str
) -> None:
    idea = orch.add_board_item(project, "Later")
    one = orch.add_board_item(project, "Login page", "with OAuth\nand tests", state="ready")
    two = orch.add_board_item(project, "Fix CI", state="ready")
    orch.move_board_item(two.id, "up")
    started = orch.add_board_item(project, "Already going", state="in_progress")

    result = orch.dispatch_board(project)
    lead_id = result["agent_id"]
    assert orch.agent(lead_id).role == "lead" and orch.lead(project).id == lead_id
    assert [item["id"] for item in result["items"]] == [two.id, one.id]
    (text,) = messages(orch, lead_id)
    assert result["run_id"] == orch.store.runs_of(lead_id)[0].id
    assert orch.store.meta(result["run_id"]).sender is None  # a message from the user
    assert text.startswith(f"Board items ready for project {project} (2 items)")
    assert f"#{two.id} Fix CI" in text and f"#{one.id} Login page\nwith OAuth\nand tests" in text
    assert text.index(f"#{two.id}") < text.index(f"#{one.id}")
    assert "update_board_item" in text.splitlines()[-1]
    assert "Later" not in text and "Already going" not in text

    progress = orch.board_items(project, "in_progress")
    assert [i.id for i in progress] == [started.id, two.id, one.id]
    assert [i.agent_id for i in progress] == [None, lead_id, lead_id]
    assert orch.board_items(project, "ready") == [] and orch.board_item(idea.id).state == "idea"

    again = orch.dispatch_board(project)  # nothing is ready any more: nothing is sent
    assert again == {"items": [], "agent_id": None, "run_id": None}
    assert len(messages(orch, lead_id)) == 1
    settle(orch, lead_id)


def test_dispatch_sends_only_the_confirmed_items_still_ready(
    orch: Orchestrator, project: str
) -> None:
    one = orch.add_board_item(project, "one", state="ready")
    two = orch.add_board_item(project, "two", state="ready")
    shown = [one.id, two.id]  # what the owner saw and confirmed
    orch.update_board_item(two.id, {"state": "idea"})  # meanwhile: no longer ready
    late = orch.add_board_item(project, "late", state="ready")  # and one more is

    result = orch.dispatch_board(project, shown)
    assert [item["id"] for item in result["items"]] == [one.id]
    (text,) = messages(orch, result["agent_id"])
    assert "(1 item)" in text and f"#{late.id} late" not in text
    assert orch.board_item(late.id).state == "ready" and orch.board_item(two.id).state == "idea"

    nothing = orch.dispatch_board(project, [one.id, two.id])  # none of them ready now
    assert nothing == {"items": [], "agent_id": None, "run_id": None}
    assert len(messages(orch, result["agent_id"])) == 1
    with pytest.raises(OrchestratorError, match="ids must be a list"):
        orch.dispatch_board(project, "all")
    with pytest.raises(OrchestratorError, match="ids must be a list"):
        orch.dispatch_board(project, [True])
    settle(orch, result["agent_id"])


def test_nothing_ready_sends_nothing_and_creates_no_lead(orch: Orchestrator, project: str) -> None:
    item = orch.add_board_item(project, "just an idea")
    assert orch.dispatch_board(project) == {"items": [], "agent_id": None, "run_id": None}
    assert orch.dispatch_board(project, [item.id])["items"] == []
    assert orch.store.list_agents(project) == []
    with pytest.raises(OrchestratorError, match="unknown project"):
        orch.dispatch_board("nope")


def test_a_failed_send_leaves_the_items_ready(
    orch: Orchestrator, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    item = orch.add_board_item(project, "x", state="ready")

    def broken(*args, **kwargs):
        raise OrchestratorError("cannot send")

    lead_id = lead(orch, project)
    monkeypatch.setattr(orch, "send", broken)
    with pytest.raises(OrchestratorError, match="cannot send"):
        orch.dispatch_board(project)
    restored = orch.board_item(item.id)
    assert (restored.state, restored.agent_id, restored.position) == ("ready", None, 0)
    assert messages(orch, lead_id) == []


# -- CLI and API -------------------------------------------------------------


def test_cli_lists_adds_edits_moves_and_dispatches(orch: Orchestrator, project: str) -> None:
    runner = CliRunner()

    assert runner.invoke(cli.app, ["board"]).output.strip() == "the board is empty"
    added = runner.invoke(cli.app, ["board", "add", "-p", project, "Login", "-d", "OAuth"])
    assert added.exit_code == 0, added.output
    first = orch.board_items(project)[0].id
    assert f"#{first} added to {project} · idea" in added.output
    runner.invoke(cli.app, ["board", "add", "-p", project, "Search", "--state", "idea"])
    second = orch.board_items(project)[1].id

    listed = runner.invoke(cli.app, ["board", "-p", project])
    assert listed.exit_code == 0
    assert f"{project} · idea" in listed.output and f"#{first}  Login" in listed.output
    assert "OAuth" in listed.output

    moved = runner.invoke(cli.app, ["board", "move", str(second), "up"])
    assert moved.exit_code == 0 and f"#{second} is now 1 of 2 in {project} · idea" in moved.output
    edited = runner.invoke(
        cli.app, ["board", "edit", str(first), "--state", "ready", "--branch", "orch/login"]
    )
    assert edited.exit_code == 0, edited.output
    assert f"#{first} {project} · ready" in edited.output and "[orch/login]" in edited.output
    ready = runner.invoke(cli.app, ["board", "-p", project, "--state", "ready"]).output
    assert f"#{first}  Login" in ready and "Search" not in ready

    bad = runner.invoke(cli.app, ["board", "edit", str(first), "--state", "nope"])
    assert bad.exit_code == 1 and "unknown state" in bad.output
    unknown = runner.invoke(cli.app, ["board", "add", "-p", "nope", "x"])
    assert unknown.exit_code == 1 and "unknown project" in unknown.output
    assert runner.invoke(cli.app, ["board", "edit", str(first)]).exit_code == 1

    sent = runner.invoke(cli.app, ["board", "dispatch", "-p", project])
    assert sent.exit_code == 0, sent.output
    lead_id = orch.lead(project).id
    assert f"#{first} -> {lead_id}  run" in sent.output
    none = runner.invoke(cli.app, ["board", "dispatch", "-p", project])
    assert "nothing sent" in none.output and len(messages(orch, lead_id)) == 1
    settle(orch, lead_id)


def test_api_lists_adds_edits_moves_and_dispatches(orch: Orchestrator, project: str) -> None:
    client = TestClient(app, base_url="http://localhost")
    lead_id = lead(orch, project)

    assert client.post("/api/board/add", json={"project": project, "title": "x"}).status_code == 403
    added = client.post(
        "/api/board/add", json={"project": project, "title": "Login", "description": "d"},
        headers=ORIGIN,
    )  # fmt: skip
    assert added.status_code == 200 and added.json()["state"] == "idea"
    first = added.json()["id"]
    second = client.post(
        "/api/board/add", json={"project": project, "title": "CI", "state": "ready"}, headers=ORIGIN
    ).json()["id"]
    bad = client.post("/api/board/add", json={"project": project, "title": ""}, headers=ORIGIN)
    assert bad.status_code == 400 and "title" in bad.json()["error"]
    assert client.get("/api/board").status_code == 400  # project is required

    items = client.get(f"/api/board?project={project}").json()["items"]
    assert [item["id"] for item in items] == [first, second]
    assert client.get(f"/api/board?project={project}&state=ready").json()["items"] == [items[1]]

    edited = client.post(
        f"/api/board/{first}",
        json={"title": "Login page", "state": "ready", "agent": lead_id, "branch": "b"},
        headers=ORIGIN,
    )
    assert edited.status_code == 200
    assert edited.json() | {"updated_at": ""} == items[0] | {
        "title": "Login page", "state": "ready", "position": 1, "agent_id": lead_id,
        "branch": "b", "updated_at": "",
    }  # fmt: skip
    cleared = client.post(f"/api/board/{first}", json={"agent": None}, headers=ORIGIN).json()
    assert cleared["agent_id"] is None and cleared["branch"] == "b"
    moved = client.post(f"/api/board/{first}/move", json={"direction": "up"}, headers=ORIGIN)
    assert moved.status_code == 200
    ready = client.get(f"/api/board?project={project}&state=ready").json()["items"]
    assert [item["id"] for item in ready] == [first, second]
    missing = client.post("/api/board/999", json={"title": "y"}, headers=ORIGIN)
    assert missing.status_code == 400 and "#999" in missing.json()["error"]

    sent = client.post("/api/board/dispatch", json={"project": project}, headers=ORIGIN).json()
    assert sent["agent_id"] == lead_id and [item["id"] for item in sent["items"]] == [first, second]
    assert all(item["state"] == "in_progress" for item in sent["items"])
    again = client.post("/api/board/dispatch", json={"project": project}, headers=ORIGIN).json()
    assert again["items"] == [] and len(messages(orch, lead_id)) == 1
    settle(orch, lead_id)


def test_api_adds_with_links_edits_only_what_is_sent_and_dispatches_ids(
    orch: Orchestrator, project: str
) -> None:
    client = TestClient(app, base_url="http://localhost")
    lead_id = lead(orch, project)
    post = lambda path, body: client.post(path, json=body, headers=ORIGIN)  # noqa: E731

    typo = post("/api/board/add", {"project": project, "title": "Login", "agent": "lead-dmeo"})
    assert typo.status_code == 400 and "no agent 'lead-dmeo'" in typo.json()["error"]
    assert orch.board_items(project) == []  # nothing stored by the failed save
    added = post(
        "/api/board/add",
        {"project": project, "title": "Login", "state": "ready", "agent": lead_id, "branch": "b"},
    ).json()
    assert (added["agent_id"], added["branch"], added["state"]) == (lead_id, "b", "ready")
    assert len(orch.board_items(project)) == 1

    # Meanwhile the lead finishes it; the owner's save names the title only.
    orch.update_board_item(added["id"], {"state": "done", "branch": "orch/login"})
    saved = post(f"/api/board/{added['id']}", {"title": "Login page"}).json()
    assert (saved["title"], saved["state"], saved["branch"]) == ("Login page", "done", "orch/login")
    assert saved["agent_id"] == lead_id

    one = post("/api/board/add", {"project": project, "title": "one", "state": "ready"}).json()
    late = post("/api/board/add", {"project": project, "title": "late", "state": "ready"}).json()
    sent = post("/api/board/dispatch", {"project": project, "ids": [one["id"]]}).json()
    assert [item["id"] for item in sent["items"]] == [one["id"]]
    assert orch.board_item(late["id"]).state == "ready"
    bad = post("/api/board/dispatch", {"project": project, "ids": "all"})
    assert bad.status_code == 400 and "ids must be a list" in bad.json()["error"]
    settle(orch, lead_id)
