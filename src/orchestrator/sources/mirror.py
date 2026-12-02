"""The board as a read-only, partial mirror of a project's task sources (§8 of
docs/project-environments-design.md): what each source last said (table `board_external`),
what sync last established on each item (`board_mirror`), the state of each source's sync
(`task_sources`) and the merge rule.

**Storing a fetch** (`store_fetch`): a complete fetch updates the source's rows, adds new
ones (linked to the item another source's row of the same external id has) and sets
`gone_at` on those it no longer lists. A failed fetch stores nothing.

**The merge rule** (`merge`): for every external id, one desired value per field from every
linked source's stored values (not only the sources fetched now, so a failed or not yet
polled source cannot flip an item), in `precedence` order (then the profile's order):
title and description from the first source that has the task, the state from the first
source whose mapped state counts. A source's state counts only where that board state
mirrors that source (`[board.states]`); every other state is `local`, never entered or left
by sync. A source whose task is gone contributes nothing. Then per field, against `applied`
(what sync last established) and the item's current value:

- desired == applied: nothing (upstream did not change; local edits stand);
- current == applied: take desired; current == desired: agreement; applied := desired;
- otherwise a conflict: the current value stays and both are recorded (`board_mirror`).

An `in_progress` item with an agent is never moved back to `idea` or `ready` (a conflict
instead). A new task whose state counts is added at the end of that state, unless its
external id has a tombstone: a link row whose item is gone (the owner deleted it). Gone in
every linked source: the item stays (`on_removed = "keep"`), or with `delete` it is deleted
when never edited but by sync, without an agent and not in progress, with its link rows,
so that a task that comes back is imported again. Every change is a board_history entry by
`Actor("auto", "sync:<source>")`. Sync never dispatches, never sets an agent or a branch and
never writes to a source.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from .. import board
from ..store import Store, now
from . import credentials
from .base import ExternalTask

LOCAL = "local"
KEEP, DELETE = "keep", "delete"
FIELDS = ("title", "description", "state")
SYNC_RULE = "sync:"  # an Actor("auto", "sync:<source>") made the change
DEFAULT_POLL = 600
MIN_POLL = 60
MAX_BACKOFF = 3600
MAX_RETRY_AFTER = 24 * 3600  # the longest wait a server's Retry-After sets


class ProjectGone(Exception):
    """The project was removed while its sync ran: the sync writes nothing more."""


def alive(conn: sqlite3.Connection, project: str) -> None:
    """In a writing transaction: raise ProjectGone when the project is no longer registered,
    so that a sync racing the project's removal adds no rows and no items for it."""
    if conn.execute("SELECT 1 FROM projects WHERE name = ?", (project,)).fetchone() is None:
        raise ProjectGone(project)


def actor(source: str) -> board.Actor:
    return board.Actor(board.AUTO_KIND, SYNC_RULE + source)


def poll_seconds(value: Any) -> int:
    """A source's `poll` ("5m") in seconds: DEFAULT_POLL when unset or unreadable, at least
    MIN_POLL."""
    if isinstance(value, str) and len(value) >= 2 and value[:-1].isdigit():
        unit = {"s": 1, "m": 60, "h": 3600}.get(value[-1])
        if unit:
            return max(MIN_POLL, int(value[:-1]) * unit)
    return DEFAULT_POLL


def config_hash(config: dict[str, Any]) -> str:
    text = json.dumps(config, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def later(seconds: float, start: datetime | None = None) -> str:
    moment = (start or datetime.now(UTC)) + timedelta(seconds=seconds)
    return moment.isoformat(timespec="seconds")


def backoff(poll: int, failures: int) -> int:
    """The wait after `failures` failed syncs in a row: poll, 2×poll, 4×poll … up to an hour
    (or the poll itself when that is longer)."""
    return min(poll * 2 ** max(0, failures - 1), max(poll, MAX_BACKOFF))


def fit(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1] + "…"


# -- the plan: what a profile says about its sources --------------------------------------


@dataclass
class Plan:
    """A profile's sources and board rules, as sync uses them."""

    sources: list[dict[str, Any]] = field(default_factory=list)  # with a `name` each
    precedence: list[str] = field(default_factory=list)  # every source, in order
    states: dict[str, Any] = field(default_factory=dict)  # state -> LOCAL or [sources]
    on_removed: str = KEEP

    @classmethod
    def of(cls, profile: dict[str, Any] | None) -> Plan:
        profile = profile or {}
        listed = [s for s in profile.get("sources") or [] if isinstance(s, dict)]
        sources = [s for s in listed if isinstance(s.get("name"), str)]
        names = [s["name"] for s in sources]
        table = profile.get("board") if isinstance(profile.get("board"), dict) else {}
        given = [n for n in table.get("precedence") or [] if n in names]
        order = list(dict.fromkeys([*given, *names]))
        states = table.get("states") if isinstance(table.get("states"), dict) else {}
        on_removed = DELETE if table.get("on_removed") == DELETE else KEEP
        return cls(sources, order, dict(states), on_removed)

    def source(self, name: str) -> dict[str, Any] | None:
        return next((s for s in self.sources if s["name"] == name), None)

    def mirrors(self, state: str) -> list[str]:
        """The sources a board state mirrors ([] for a local state)."""
        value = self.states.get(state, LOCAL)
        return list(value) if isinstance(value, list) else []

    def local(self, state: str) -> bool:
        return not self.mirrors(state)

    def counted(self, source: str, status: str) -> str | None:
        """The board state the source's status maps to when that state mirrors the source."""
        config = self.source(source) or {}
        mapping = config.get("status_map") if isinstance(config.get("status_map"), dict) else {}
        state = mapping.get(status)
        if state in board.STATES and source in self.mirrors(state):
            return state
        return None


# -- task_sources ------------------------------------------------------------------------


def source_rows(store: Store, project: str | None = None) -> list[dict[str, Any]]:
    query, args = "SELECT * FROM task_sources", ()
    if project is not None:
        query, args = query + " WHERE project = ?", (project,)
    with store.connection() as conn:
        rows = conn.execute(query + " ORDER BY project, source", args).fetchall()
    out = []
    for row in rows:
        shown = dict(row)
        try:
            shown["report"] = json.loads(row["report"]) if row["report"] else None
        except ValueError:
            shown["report"] = None
        shown["refused"] = _json_object(shown.get("refused"))
        out.append(shown)
    return out


def ensure(store: Store, project: str, plan: Plan) -> None:
    """A task_sources row for each source of the plan (due at once when new); the rows of
    sources the profile no longer has are deleted."""
    with store.transaction() as conn:
        alive(conn, project)
        for source in plan.sources:
            conn.execute(
                "INSERT INTO task_sources (project, source, kind) VALUES (?, ?, ?)"
                " ON CONFLICT(project, source) DO UPDATE SET kind = excluded.kind",
                (project, source["name"], str(source.get("kind"))),
            )
        names = json.dumps([s["name"] for s in plan.sources])
        conn.execute(
            "DELETE FROM task_sources WHERE project = ?"
            " AND source NOT IN (SELECT value FROM json_each(?))",
            (project, names),
        )


def request(store: Store, project: str, plan: Plan) -> int:
    """Ask for a sync of every source of the project now; how many sources."""
    ensure(store, project, plan)
    with store.transaction() as conn:
        return conn.execute(
            "UPDATE task_sources SET requested_at = ? WHERE project = ?", (now(), project)
        ).rowcount


def _json_object(text: Any) -> dict[str, Any] | None:
    try:
        value = json.loads(text) if isinstance(text, str) and text else None
    except ValueError:
        return None
    return value if isinstance(value, dict) else None


def waiting(store: Store, row: dict[str, Any] | None, source: dict[str, Any]) -> bool:
    """Whether the source stopped on a 401 or 403 and waits for its credential to change
    (set again, removed, or another named by the profile)."""
    refused = (row or {}).get("refused")
    if not isinstance(refused, dict) or refused.get("credential") != source.get("credential"):
        return False
    found = credentials.get(store, str(refused.get("credential")))
    return found is not None and found.stamp == refused.get("stamp")


def set_refused(store: Store, project: str, source: str, refused: dict[str, Any]) -> None:
    with store.transaction() as conn:
        alive(conn, project)
        conn.execute(
            "UPDATE task_sources SET refused = ? WHERE project = ? AND source = ?",
            (json.dumps(refused), project, source),
        )


def due(store: Store, project: str, plan: Plan, at: str | None = None) -> list[str]:
    """The sources of the plan to fetch now: never synced, requested, their config changed
    since, or their next_at passed; never one that waits for its credential to change."""
    at = at or now()
    rows = {row["source"]: row for row in source_rows(store, project)}
    found = []
    for source in plan.sources:
        row = rows.get(source["name"])
        if waiting(store, row, source):
            continue
        if (
            row is None
            or row["requested_at"]
            or row["next_at"] is None
            or row["next_at"] <= at
            or row["config_sha256"] != config_hash(source)
        ):
            found.append(source["name"])
    return found


def finished(
    store: Store,
    project: str,
    source: dict[str, Any],
    error: str | None,
    report: dict[str, Any] | None = None,
    started: str | None = None,
    retry_after: float | None = None,
) -> None:
    """Record a source's sync: ok (`error` None, which also ends a refusal) or failed, its
    next_at from its poll or the backoff, or a server's `retry_after` when that is longer
    (at most MAX_RETRY_AFTER), and the request it answered cleared (one made after `started`
    stays)."""
    poll = poll_seconds(source.get("poll"))
    stamp = now()
    with store.transaction() as conn:
        alive(conn, project)
        conn.execute(
            "INSERT INTO task_sources (project, source, kind) VALUES (?, ?, ?)"
            " ON CONFLICT(project, source) DO NOTHING",
            (project, source["name"], str(source.get("kind"))),
        )
        row = conn.execute(
            "SELECT failures, config_sha256 FROM task_sources WHERE project = ? AND source = ?",
            (project, source["name"]),
        ).fetchone()
        digest = config_hash(source)
        failures = 0 if row["config_sha256"] != digest else row["failures"]
        failures = 0 if error is None else failures + 1
        wait = poll if error is None else backoff(poll, failures)
        if error is not None and retry_after is not None:
            wait = max(wait, min(int(retry_after), MAX_RETRY_AFTER))
        conn.execute(
            "UPDATE task_sources SET config_sha256 = ?, last_run_at = ?, error = ?,"
            " failures = ?, next_at = ?,"
            " last_ok_at = CASE WHEN ? IS NULL THEN ? ELSE last_ok_at END,"
            " report = CASE WHEN ? IS NULL THEN ? ELSE report END,"
            " requested_at = CASE WHEN requested_at <= ? THEN NULL ELSE requested_at END,"
            " refused = CASE WHEN ? IS NULL THEN NULL ELSE refused END"
            " WHERE project = ? AND source = ?",
            (
                digest,
                stamp,
                error,
                failures,
                later(wait),
                error,
                stamp,
                error,
                json.dumps(report) if report is not None else None,
                started or stamp,
                error,
                project,
                source["name"],
            ),
        )


# -- board_external: storing a fetch -------------------------------------------------------


def store_fetch(store: Store, project: str, source: str, tasks: list[ExternalTask]) -> None:
    """What a complete fetch said: rows updated or added, the rest marked gone. A new row
    is linked to the item (or the tombstone) of another source's row with its id."""
    stamp = now()
    with store.transaction() as conn:
        alive(conn, project)
        rows = conn.execute(
            "SELECT external_id, gone_at FROM board_external WHERE project = ? AND source = ?",
            (project, source),
        ).fetchall()
        known = {row["external_id"] for row in rows}
        for task in tasks:
            values = (task.title, task.description, task.status, task.url, stamp)
            if task.external_id in known:
                conn.execute(
                    "UPDATE board_external SET title = ?, description = ?, status = ?, url = ?,"
                    " seen_at = ?, gone_at = NULL"
                    " WHERE project = ? AND source = ? AND external_id = ?",
                    (*values, project, source, task.external_id),
                )
                continue
            linked = conn.execute(
                "SELECT item_id FROM board_external WHERE project = ? AND external_id = ?"
                " AND item_id IS NOT NULL LIMIT 1",
                (project, task.external_id),
            ).fetchone()
            conn.execute(
                "INSERT INTO board_external (project, source, external_id, item_id, title,"
                " description, status, url, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (project, source, task.external_id, linked[0] if linked else None, *values),
            )
        listed = json.dumps([task.external_id for task in tasks])
        conn.execute(
            "UPDATE board_external SET gone_at = ? WHERE project = ? AND source = ?"
            " AND gone_at IS NULL AND external_id NOT IN (SELECT value FROM json_each(?))",
            (stamp, project, source, listed),
        )


# -- the merge rule ----------------------------------------------------------------------


@dataclass
class Desired:
    values: dict[str, Any]  # field -> value (a field no source speaks for is absent)
    by: dict[str, str]  # field -> the source it came from


def desired(plan: Plan, rows: list[sqlite3.Row]) -> Desired:
    """The desired values of one external id from its sources' stored rows."""
    rank = {name: n for n, name in enumerate(plan.precedence)}
    live = sorted(
        (row for row in rows if row["gone_at"] is None and row["source"] in rank),
        key=lambda row: rank[row["source"]],
    )
    values: dict[str, Any] = {}
    by: dict[str, str] = {}
    if live:
        first = live[0]
        values["title"] = fit(first["title"] or first["external_id"], board.TITLE_CHARS)
        values["description"] = fit(first["description"], board.DESCRIPTION_CHARS)
        by["title"] = by["description"] = first["source"]
    for row in live:
        state = plan.counted(row["source"], row["status"])
        if state is not None:
            values["state"], by["state"] = state, row["source"]
            break
    return Desired(values, by)


def _mirror(conn: sqlite3.Connection, item_id: int) -> tuple[dict[str, Any], dict[str, Any]]:
    row = conn.execute(
        "SELECT applied, conflict FROM board_mirror WHERE item_id = ?", (item_id,)
    ).fetchone()
    if row is None:
        return {}, {}

    def read(text: str | None) -> dict[str, Any]:
        try:
            value = json.loads(text) if text else {}
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    return read(row["applied"]), read(row["conflict"])


def _save_mirror(
    conn: sqlite3.Connection, item_id: int, applied: dict[str, Any], conflict: dict[str, Any]
) -> None:
    conn.execute(
        "INSERT INTO board_mirror (item_id, applied, conflict, updated_at) VALUES (?, ?, ?, ?)"
        " ON CONFLICT(item_id) DO UPDATE SET applied = excluded.applied,"
        " conflict = excluded.conflict, updated_at = excluded.updated_at",
        (item_id, json.dumps(applied), json.dumps(conflict) if conflict else None, now()),
    )


def _blocked(plan: Plan, item: board.Item, value: str) -> bool:
    """Whether a move of the item to the state `value` would break a guard (a conflict)."""
    return (
        item.state == board.IN_PROGRESS
        and item.agent_id is not None
        and value in (board.IDEA, board.READY)
    )


def reconcile(
    conn: sqlite3.Connection, plan: Plan, item: board.Item, want: Desired
) -> tuple[board.Item, bool, bool]:
    """Apply the rule to one linked item in `conn`: (the item after, changed, in conflict)."""
    applied, conflict = _mirror(conn, item.id)
    old_applied, old_conflict = dict(applied), dict(conflict)
    changes: dict[str, Any] = {}
    for name in FIELDS:
        if name not in want.values:
            continue
        value, current = want.values[name], getattr(item, name)
        if name == "state" and plan.local(item.state):
            continue  # a local state is never left by sync
        if value == applied.get(name):
            conflict.pop(name, None)
        elif current == value:
            applied[name] = value
            conflict.pop(name, None)
        elif current == applied.get(name) and not (name == "state" and _blocked(plan, item, value)):
            changes[name] = value
            applied[name] = value
            conflict.pop(name, None)
        else:
            conflict[name] = {"local": current, "upstream": value}
    after = item
    if changes:
        first = next(name for name in FIELDS if name in changes)
        after = board.apply_sync(conn, item, changes, actor(want.by[first]))
    if (applied, conflict) != (old_applied, old_conflict):
        _save_mirror(conn, item.id, applied, conflict)
    return after, bool(changes), bool(conflict)


TAKES = ("local", "upstream")


def resolve(
    store: Store, project: str, plan: Plan, item_id: int, take: str, by: board.Actor
) -> tuple[board.Item, list[str]]:
    """Resolve the item's recorded conflict, every field of it, in one transaction: `local`
    keeps the item's values and sets `applied := desired`, so they stand until upstream
    changes again; `upstream` writes the desired values (from every linked source's stored
    rows, as `merge` computes them) and sets `applied` to them. Both take only the upstream
    values the recorded conflict shows: when the stored rows say otherwise now (a fetch
    stored before its merge recorded the change), it is refused, to sync again. The conflict is cleared and a
    `resolve` history entry by `by` written. (the item after, the fields resolved). Raises
    ValueError: no conflict, an unknown `take`, or an `upstream` that a guard refuses (a move
    into or out of a local state, an in_progress item with an agent back to idea or ready)
    or that no source has a value for any more."""
    if take not in TAKES:
        raise ValueError(f"take must be one of: {', '.join(TAKES)}")
    names = {s["name"] for s in plan.sources}
    with store.transaction() as conn:
        alive(conn, project)
        item = board.item_in(conn, item_id)
        if item is None:
            raise ValueError(f"there is no board item #{item_id}")
        applied, conflict = _mirror(conn, item_id)
        fields = [name for name in FIELDS if name in conflict]
        if not fields:
            raise ValueError(f"#{item_id} has no sync conflict to resolve")
        rows = conn.execute(
            "SELECT * FROM board_external WHERE project = ? AND item_id = ?", (project, item_id)
        ).fetchall()
        want = desired(plan, [row for row in rows if row["source"] in names])
        changes: dict[str, Any] = {}
        for name in fields:
            if name not in want.values:
                if take == "upstream":
                    raise ValueError(
                        f"#{item_id}: no source has a {name} for it any more:"
                        " only `local` resolves it"
                    )
                continue  # nothing upstream to keep apart from: the conflict just goes
            value = want.values[name]
            shown = conflict[name].get("upstream") if isinstance(conflict[name], dict) else None
            if value != shown:  # stored after the conflict was recorded: never seen
                raise ValueError(
                    f"#{item_id}: upstream changed since the conflict was recorded ({name}):"
                    " sync again, then resolve what it shows"
                )
            if take == "upstream" and name == "state" and value != item.state:
                if plan.local(item.state) or plan.local(value):
                    raise ValueError(
                        f"#{item_id} is in {item.state}, a local state: sync never moves an"
                        f" item into or out of one, so `upstream` cannot move it to {value}"
                    )
                if _blocked(plan, item, value):
                    raise ValueError(
                        f"#{item_id} is in_progress with agent {item.agent_id}: `upstream`"
                        f" cannot move it back to {value}; clear the agent first, or keep"
                        " the local state"
                    )
            if take == "upstream":
                changes[name] = value
            applied[name] = value
        for name in fields:
            conflict.pop(name, None)
        note = {"conflict": ", ".join(fields), "taken": take}
        after = board.apply_sync(conn, item, changes, by, resolved=note)
        _save_mirror(conn, item_id, applied, conflict)
    return after, fields


def _local_edits(conn: sqlite3.Connection, item_id: int) -> bool:
    """Whether anyone but sync changed the item (its history; an unrecorded gap counts)."""
    row = conn.execute(
        "SELECT 1 FROM board_history WHERE item_id = ? AND NOT (actor_kind = ?"
        " AND actor LIKE ?) LIMIT 1",
        (item_id, board.AUTO_KIND, SYNC_RULE + "%"),
    ).fetchone()
    return row is not None


def merge(store: Store, project: str, plan: Plan) -> dict[str, list[int]]:
    """The rule over every external id of the project, from the stored rows; one transaction
    per item, each checking first that the project is still registered (ProjectGone).
    {"added", "changed", "conflicts", "gone", "deleted"}: item ids."""
    report: dict[str, list[int]] = {
        key: [] for key in ("added", "changed", "conflicts", "gone", "deleted")
    }
    with store.connection() as conn:
        conn.execute("DELETE FROM board_mirror WHERE item_id NOT IN (SELECT id FROM board_items)")
        rows = conn.execute(
            "SELECT * FROM board_external WHERE project = ? ORDER BY id", (project,)
        ).fetchall()
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        groups.setdefault(row["external_id"], []).append(row)
    names = {s["name"] for s in plan.sources}
    for external_id, group in groups.items():
        mine = [row for row in group if row["source"] in names]
        if not mine:
            continue  # only sources the profile no longer has
        want = desired(plan, mine)
        item_id = next((row["item_id"] for row in group if row["item_id"] is not None), None)
        if item_id is None:
            _import(store, project, plan, external_id, mine, want, report)
            continue
        with store.transaction() as conn:
            alive(conn, project)
            item = board.item_in(conn, item_id)
            conn.execute(
                "UPDATE board_external SET item_id = ? WHERE project = ? AND external_id = ?"
                " AND item_id IS NULL",
                (item_id, project, external_id),
            )
            if item is None:
                continue  # a tombstone: deleted by the owner, never imported again
            if all(row["gone_at"] for row in mine):
                report["gone"].append(item_id)
                if (
                    plan.on_removed == DELETE
                    and item.agent_id is None
                    and item.state != board.IN_PROGRESS
                    and not _local_edits(conn, item_id)
                ):
                    board.delete_in(conn, [item_id])
                    conn.execute(
                        "DELETE FROM board_external WHERE project = ? AND external_id = ?",
                        (project, external_id),
                    )
                    report["deleted"].append(item_id)
                continue
            _, changed, conflicted = reconcile(conn, plan, item, want)
            if changed:
                report["changed"].append(item_id)
            if conflicted:
                report["conflicts"].append(item_id)
    return report


def _import(
    store: Store,
    project: str,
    plan: Plan,
    external_id: str,
    rows: list[sqlite3.Row],
    want: Desired,
    report: dict[str, list[int]],
) -> None:
    """A task no item has: added at the end of its state when that state counts; one gone
    everywhere before it was imported is forgotten."""
    if all(row["gone_at"] for row in rows):
        with store.transaction() as conn:
            alive(conn, project)
            conn.execute(
                "DELETE FROM board_external WHERE project = ? AND external_id = ?"
                " AND item_id IS NULL",
                (project, external_id),
            )
        return
    if "state" not in want.values:
        return  # its state counts nowhere: not imported (yet)
    values = want.values

    def link(conn: sqlite3.Connection, item: board.Item) -> dict[str, Any]:
        alive(conn, project)  # raising here rolls the new item back
        conn.execute(
            "UPDATE board_external SET item_id = ? WHERE project = ? AND external_id = ?",
            (item.id, project, external_id),
        )
        _save_mirror(conn, item.id, dict(values), {})
        return {"external": external_id}

    item = board.add(
        store,
        project,
        values["title"],
        values["description"],
        values["state"],
        actor=actor(want.by["state"]),
        extra=link,
    )
    report["added"].append(item.id)


# -- removal ---------------------------------------------------------------------------


def delete_project(store: Store, project: str) -> int:
    """Delete the project's task_sources and board_external rows (it is removed, or
    registered again under a name older code left rows of); how many. Its board_mirror rows
    go with its items (board.ITEM_TABLES); leftovers are swept by `merge` and here."""
    with store.transaction() as conn:
        count = 0
        for table in ("task_sources", "board_external"):
            count += conn.execute(f"DELETE FROM {table} WHERE project = ?", (project,)).rowcount
        conn.execute("DELETE FROM board_mirror WHERE item_id NOT IN (SELECT id FROM board_items)")
    return count


def ages(store: Store, projects: Iterable[str] | None = None) -> dict[str, list[dict[str, Any]]]:
    """Each project's sources as the board shows them: {project: [{name, kind, last_ok_at,
    last_run_at, error, failures, next_at, requested_at, unmapped, refused}]}."""
    wanted = set(projects) if projects is not None else None
    found: dict[str, list[dict[str, Any]]] = {}
    for row in source_rows(store):
        if wanted is not None and row["project"] not in wanted:
            continue
        report = row["report"] or {}
        found.setdefault(row["project"], []).append(
            {
                "name": row["source"],
                "kind": row["kind"],
                "last_ok_at": row["last_ok_at"],
                "last_run_at": row["last_run_at"],
                "error": row["error"],
                "failures": row["failures"],
                "next_at": row["next_at"],
                "requested_at": row["requested_at"],
                "unmapped": report.get("unmapped") or [],
                # a 401 or 403 stopped it until this credential changes (None: it did not)
                "refused": (row.get("refused") or {}).get("credential"),
            }
        )
    return found
