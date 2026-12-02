"""Where task sources sync (§8 of docs/project-environments-design.md, "When and where it
runs"): never inline in a request, always in a child process.

- `sync_project` is what the child (`python -m orchestrator.sync PROJECT`) does: under a
  per-project flock in `run/` (released by the operating system when the process exits or
  is killed), it fetches the project's due sources (all with `force`), stores each complete
  fetch and runs the merge rule (sources/mirror.py).
- `run_child` starts that child and kills its process group at the deadline (DEADLINE_SECONDS),
  recording a timeout for the sources it did not finish.
- The dashboard server (`spartito web`, which the background service runs) runs a `Timer`:
  every TICK_SECONDS it starts a child for each project with a due source (next_at passed,
  never synced, config changed, or requested).
- `request` (`spartito board sync`, the MCP tool `sync_board`) only marks the project's
  sources requested; the server's timer runs it. With no server running, the command runs
  the child itself (`run_child`), with the same deadline and kill.
- Otherwise nothing syncs: the boards show how old their data is (mirror.ages).

Phase 6, issue trackers: a source that needs a credential gets it resolved in the child
(sources/credentials.py; missing: reported and retried with the backoff, never sent empty)
and an https-only client (sources/http.py). A 401 or 403 stops the source until its
credential changes, with one decision for the project's lead (`refused`); a 429 or 503 waits
for the server's Retry-After. Within one round (`tick`: one timer tick, one `board sync`),
fetches with the same (kind, url, credential, query) are made once (`shared`): the first
child fetches under a lock and stores the result for the round, the others read it.
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import signal
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any, Protocol

from .. import board, config, decisions, profiles, sources
from ..errors import OrchestratorError
from ..models import Project
from ..sources import credentials, mirror
from ..sources.http import HttpClient
from ..store import Store, now
from . import upgrade
from .dispatch import LEAD_ROLE, ORCHESTRATOR_ID

DEADLINE_SECONDS = 60.0  # a child is killed when it runs longer
TICK_SECONDS = 15.0  # how often the server's timer looks for due sources
KILL_WAIT = 2.0  # seconds a killed child gets to be reaped
ERROR_CHARS = 500
# How long removing a project waits for its running sync: the child ends by its own limit
# (sync.py: the deadline plus a second) even when no parent kills it.
REMOVAL_WAIT = DEADLINE_SECONDS + 5.0
BUSY = 3  # the child's exit code when another process holds the project's lock
SHARED_KEEP_SECONDS = 600  # a round's shared fetches are deleted once this old


class Facade(Protocol):
    store: Store

    def project(self, name: str) -> Project: ...


def lock_path(project: str) -> Path:
    return config.runtime_dir() / f"sync-{project}.lock"


def take_lock(project: str) -> int | None:
    """The project's sync lock, held until the descriptor is closed or the process ends;
    None when another process holds it."""
    fd = os.open(lock_path(project), os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    return fd


@contextlib.contextmanager
def project_lock(project: str, wait: float | None = None) -> Iterator[None]:
    """Hold the project's sync lock for a change that must not race a sync (removing the
    project, registering its name again): wait up to `wait` seconds (REMOVAL_WAIT) for a
    running sync, which its own limit ends; an OrchestratorError if it is still held."""
    wait = REMOVAL_WAIT if wait is None else wait
    end = time.monotonic() + wait
    fd = take_lock(project)
    while fd is None:
        if time.monotonic() >= end:
            raise OrchestratorError(
                f"a sync of project '{project}' is still running after {wait:g} s: try again"
            )
        time.sleep(0.05)
        fd = take_lock(project)
    try:
        yield
    finally:
        os.close(fd)


def locked(project: str) -> bool:
    """Whether a process holds the project's sync lock now."""
    fd = take_lock(project)
    if fd is None:
        return True
    os.close(fd)
    return False


def plan_of(store: Store, project: Project) -> mirror.Plan:
    """The sources of the project's effective profile (none without an approved one)."""
    return mirror.Plan.of(profiles.effective(store, project.name, project.path))


# -- in the child ------------------------------------------------------------------------


def fetch(
    store: Store,
    project: Project,
    source: dict[str, Any],
    deadline: float,
    tick: str | None = None,
) -> list[sources.ExternalTask]:
    """One source's tasks, complete, or SourceError (Unavailable: its credential; Refused,
    RetryLater: the server's answer). One with a credential is shared within the round
    `tick` with every other fetch of the same kind, url, credential and query, once its own
    credential is checked."""
    kind = source.get("kind")
    adapter = sources.get(kind) if isinstance(kind, str) else None
    if adapter is None:
        raise sources.SourceError(f"unknown source kind {kind!r}")
    secret = None
    if getattr(adapter, "needs_credential", False):
        name = source.get("credential")
        if not isinstance(name, str):
            raise sources.Unavailable(
                "the source names no credential its approval bound: approve the profile again"
            )
        secret = credentials.resolve(store, name, str(kind), source.get("url"))
    ctx = sources.SourceContext(
        project.name,
        Path(project.path),
        project.base_branch,
        source,
        deadline,
        secret,
        HttpClient(deadline, secret),
    )

    def run() -> list[sources.ExternalTask]:
        return sources.checked(adapter.fetch(ctx), str(kind))

    try:
        if secret is None or tick is None:
            return run()
        return shared(store, shared_key(str(kind), source, secret), tick, deadline, run)
    except Exception as exc:
        text = str(exc) if isinstance(exc, sources.SourceError) else repr(exc)
        if secret is not None and secret.value in text:  # never in an error or a report
            raise sources.SourceError(text.replace(secret.value, "***")) from None
        raise


# The keys of a [[sources]] table that change only what Spartito makes of a fetch, never the
# fetch itself: they are left out of a shared fetch's key (the credential by its stamp).
LOCAL_KEYS = ("name", "poll", "status_map", "credential")


def shared_key(kind: str, source: dict[str, Any], secret: credentials.Secret) -> str:
    """What makes two fetches the same: the kind, the whole source table but LOCAL_KEYS (so
    any key of an adapter's own counts), and the credential as set now."""
    table = {key: value for key, value in source.items() if key not in LOCAL_KEYS}
    text = json.dumps([kind, table, secret.stamp], sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


def shared(
    store: Store,
    key: str,
    tick: str,
    deadline: float,
    run: Callable[[], list[sources.ExternalTask]],
) -> list[sources.ExternalTask]:
    """The round's fetch of `key`: read when another child of the round made it, else made
    now (`run`) and kept for the round. A lock per key keeps a second child waiting while
    the first fetches; a failed fetch is not kept."""
    path = config.runtime_dir() / f"fetch-{key[:32]}.lock"
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise sources.SourceError("the sync's deadline passed") from None
                time.sleep(0.05)
        with store.connection() as conn:
            row = conn.execute(
                "SELECT tasks FROM source_fetches WHERE key = ? AND tick = ?", (key, tick)
            ).fetchone()
        if row is not None:
            return [sources.ExternalTask(**task) for task in json.loads(row["tasks"])]
        tasks = run()
        stamp = now()
        old = mirror.later(-SHARED_KEEP_SECONDS)
        with store.transaction() as conn:
            conn.execute("DELETE FROM source_fetches WHERE fetched_at < ?", (old,))
            conn.execute(
                "INSERT OR REPLACE INTO source_fetches (key, tick, tasks, fetched_at)"
                " VALUES (?, ?, ?, ?)",
                (key, tick, json.dumps([vars(task) for task in tasks]), stamp),
            )
        return tasks
    finally:
        os.close(fd)


def project_agent(store: Store, project: str) -> Any:
    """Whom a decision about the project's sources goes to: its lead, else the top-level
    orchestrator; None when neither exists."""
    for agent in store.list_agents(project):
        if agent.role == LEAD_ROLE and agent.parent_id in (None, ORCHESTRATOR_ID):
            return agent
    return store.get_agent(ORCHESTRATOR_ID)


def refused(store: Store, project: str, source: dict[str, Any], exc: sources.Refused) -> int | None:
    """A 401 or 403: the source waits until its credential changes (mirror.waiting), and
    one decision says so, for the project's lead; its id (None: none opened now)."""
    name = str(source.get("credential"))
    found = credentials.get(store, name)
    stamp = found.stamp if found else None
    row = next(
        (r for r in mirror.source_rows(store, project) if r["source"] == source["name"]), None
    )
    before = (row or {}).get("refused") or {}
    if before.get("credential") == name and before.get("stamp") == stamp:
        return None  # asked already for this credential as it is set
    decision_id = None
    agent = project_agent(store, project)
    if agent is not None:
        cli = config.CLI_NAME
        host = found.host if found else "its host"
        question = (
            f"Task source '{source['name']}' of '{project}' stopped: {host} refused credential"
            f" '{name}' (HTTP {exc.status}). It syncs again once the credential is set again."
        )
        recommendation = (
            f"Check the token's access on {host}, then set it again: `{cli} source credential"
            f" set {name} --kind {source.get('kind')} --url {source.get('url')}`. A read-only"
            " token is enough."
        )
        try:
            decision_id = decisions.record(store, agent, question, None, recommendation).id
        except ValueError as error:  # too long a name: the board header still says it
            print(f"sync: {project}: no decision: {error}", file=sys.stderr)
    mirror.set_refused(
        store,
        project,
        source["name"],
        {"credential": name, "stamp": stamp, "decision_id": decision_id, "status": exc.status},
    )
    return decision_id


def sync_project(
    store: Store, name: str, deadline: float, force: bool = False, tick: str | None = None
) -> dict[str, Any]:
    """Fetch the project's due sources (every one with `force`, but for one that waits for
    its credential) and merge, under its lock: {project, fetched: {source: tasks}, errors:
    {source: why}, merged: mirror.merge's report} or {project, busy: True}. `tick`: the
    round, whose fetches are shared."""
    fd = take_lock(name)
    if fd is None:
        return {"project": name, "busy": True}
    try:
        return _sync_locked(store, name, deadline, force, tick)
    except mirror.ProjectGone:  # removed while it ran: nothing more is written
        return {"project": name, "gone": True}
    finally:
        os.close(fd)


def _sync_locked(
    store: Store, name: str, deadline: float, force: bool, tick: str | None = None
) -> dict[str, Any]:
    """sync_project under the lock; mirror.ProjectGone once the project is removed."""
    project = store.get_project(name)
    if project is None:
        raise mirror.ProjectGone(name)
    plan = plan_of(store, project)
    mirror.ensure(store, name, plan)
    wanted = {s["name"] for s in plan.sources} if force else set(mirror.due(store, name, plan))
    started = now()
    fetched: dict[str, int] = {}
    errors: dict[str, str] = {}
    rows = {row["source"]: row for row in mirror.source_rows(store, name)}
    for source in plan.sources:
        if source["name"] not in wanted:
            continue
        if mirror.waiting(store, rows.get(source["name"]), source):
            errors[source["name"]] = (
                f"refused: credential '{source.get('credential')}' waits to be set again"
            )
            continue
        try:
            tasks = fetch(store, project, source, deadline, tick)
        except Exception as exc:  # a failed fetch stores nothing
            why = str(exc) if isinstance(exc, sources.SourceError) else repr(exc)
            errors[source["name"]] = why[:ERROR_CHARS]
            wait = exc.retry_after if isinstance(exc, sources.RetryLater) else None
            mirror.finished(
                store, name, source, errors[source["name"]], started=started, retry_after=wait
            )
            if isinstance(exc, sources.Refused):
                refused(store, name, source, exc)
            continue
        mapping = source.get("status_map") if isinstance(source.get("status_map"), dict) else {}
        unmapped = sorted({task.status for task in tasks if task.status not in mapping})
        mirror.store_fetch(store, name, source["name"], tasks)
        report = {"tasks": len(tasks), "unmapped": unmapped[:50]}
        mirror.finished(store, name, source, None, report, started)
        fetched[source["name"]] = len(tasks)
    merged = mirror.merge(store, name, plan) if plan.sources else {}
    return {"project": name, "fetched": fetched, "errors": errors, "merged": merged}


# -- the child process -----------------------------------------------------------------


def _timed_out(store: Store, name: str, since: str, deadline: float, force: bool) -> list[str]:
    """Record a timeout for the sources the killed child was to fetch and did not finish
    (their last run is from before it started); their names."""
    project = store.get_project(name)
    if project is None:
        return []
    plan = plan_of(store, project)
    rows = {row["source"]: row for row in mirror.source_rows(store, name)}
    wanted = {s["name"] for s in plan.sources} if force else set(mirror.due(store, name, plan))
    hit = []
    for source in plan.sources:
        row = rows.get(source["name"])
        finished = row is not None and row["last_run_at"] and row["last_run_at"] >= since
        if source["name"] in wanted and not finished:
            why = f"timed out: the sync was stopped after {deadline:g} s"
            mirror.finished(store, name, source, why, started=since)
            hit.append(source["name"])
    return hit


def run_child(
    store: Store,
    name: str,
    force: bool = False,
    deadline: float | None = None,
    started: Callable[[subprocess.Popen], None] | None = None,
    tick: str | None = None,
) -> dict[str, Any]:
    """Sync one project in a child process, killed (its whole process group) when it runs
    past `deadline` seconds (DEADLINE_SECONDS). What the child reported, or {project,
    timeout: True, sources: [the ones recorded as timed out]}, or {project, error}.
    `started(proc)`: told of the child once it runs (the server's timer, to stop it).
    `tick`: the round, whose fetches the children share."""
    deadline = DEADLINE_SECONDS if deadline is None else deadline
    args = [sys.executable, "-m", "orchestrator.sync", name, "--deadline", f"{deadline:g}"]
    args += ["--tick", tick] if tick else []
    since = now()
    proc = subprocess.Popen(
        [*args, *(["--force"] if force else [])],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env={**os.environ, "ORCH_HOME": str(config.home())},
        start_new_session=True,  # a group of its own, killed whole
    )
    if started is not None:
        started(proc)
    try:
        out, err = proc.communicate(timeout=deadline)
    except subprocess.TimeoutExpired:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(proc.pid, signal.SIGKILL)
        with contextlib.suppress(subprocess.TimeoutExpired):
            proc.communicate(timeout=KILL_WAIT)
        try:
            hit = _timed_out(store, name, since, deadline, force)
        except mirror.ProjectGone:  # removed meanwhile: nothing left to record
            hit = []
        return {"project": name, "timeout": True, "sources": hit}
    lines = [line for line in out.splitlines() if line.strip()]
    try:
        reply = json.loads(lines[-1]) if lines else None
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        why = (err.strip().splitlines() or [f"exit code {proc.returncode}"])[-1]
        return {"project": name, "error": why[:ERROR_CHARS]}
    return reply


# -- requests, the server's timer ------------------------------------------------------


def synced_projects(orch: Facade, name: str | None = None) -> list[tuple[Project, mirror.Plan]]:
    """The projects with task sources in their effective profile (`name`: that one, or an
    OrchestratorError saying it has none)."""
    if name is not None:
        project = orch.project(name)
        plan = plan_of(orch.store, project)
        if not plan.sources:
            raise OrchestratorError(
                f"project '{project.name}' has no task sources: none in an approved profile"
            )
        return [(project, plan)]
    found = []
    for project in orch.store.list_projects():
        try:
            plan = plan_of(orch.store, project)
        except Exception as exc:  # one unreadable profile does not stop the others
            print(f"sync: {project.name}: {exc!r}", file=sys.stderr)
            continue
        if plan.sources:
            found.append((project, plan))
    return found


def server_running() -> bool:
    return upgrade.live_server() is not None


def request(orch: Facade, name: str | None = None) -> dict[str, Any]:
    """Mark the sources of one project (None: of every project with sources) requested.
    {requested: [project names], server: whether a dashboard server runs to sync them}."""
    found = synced_projects(orch, name)
    for project, plan in found:
        mirror.request(orch.store, project.name, plan)
    return {"requested": [project.name for project, _ in found], "server": server_running()}


def new_tick() -> str:
    """A round of syncs whose fetches are shared."""
    return uuid.uuid4().hex


def run_now(orch: Facade, name: str | None = None) -> list[dict[str, Any]]:
    """Sync the projects now, each in its killed-at-the-deadline child, in this process's
    environment (`spartito board sync` with no server running), as one round."""
    tick = new_tick()
    return [
        run_child(orch.store, project.name, force=True, tick=tick)
        for project, _ in synced_projects(orch, name)
    ]


def resolve(
    orch: Facade, item_id: int, take: str, actor: board.Actor | None = None
) -> dict[str, Any]:
    """Resolve a board item's sync conflict (mirror.resolve), taking the `local` or the
    `upstream` values, with the project's effective profile: {item: board.Item, fields: the
    fields resolved, take}. An OrchestratorError says why it cannot be done."""
    try:
        item = board.get(orch.store, item_id)
        project = orch.project(item.project)
        plan = plan_of(orch.store, project)
        after, fields = mirror.resolve(
            orch.store, project.name, plan, item_id, take, actor or board.OWNER
        )
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from None
    except mirror.ProjectGone:
        raise OrchestratorError(f"project '{item.project}' is no longer registered") from None
    return {"item": after, "fields": fields, "take": take}


def due_projects(orch: Facade) -> list[str]:
    """The projects with a source to sync now."""
    return [
        project.name
        for project, plan in synced_projects(orch)
        if mirror.due(orch.store, project.name, plan)
    ]


class Timer:
    """The dashboard server's timer: a daemon thread that, every TICK_SECONDS, starts a
    child for each project with a due source, one at a time per project."""

    def __init__(self, make: Any, tick: float | None = None) -> None:
        self.make = make  # () -> a facade, one per tick (a thread of its own)
        self.tick = TICK_SECONDS if tick is None else tick
        self.stop_event = threading.Event()
        self.running: set[str] = set()
        self.children: dict[str, subprocess.Popen] = {}
        self.guard = threading.Lock()
        self.thread: threading.Thread | None = None

    def start(self) -> Timer:
        self.thread = threading.Thread(target=self._loop, name="task-sync", daemon=True)
        self.thread.start()
        return self

    def stop(self) -> None:
        """No more ticks, and every child it started killed (its process group): with the
        server gone nothing would kill one at its deadline."""
        self.stop_event.set()
        with self.guard:
            children = list(self.children.values())
        for proc in children:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(proc.pid, signal.SIGKILL)

    def _loop(self) -> None:
        while not self.stop_event.wait(self.tick):
            self.once()

    def once(self) -> list[str]:
        """Start the due projects' children (each in a thread); their names."""
        try:
            orch = self.make()
            names = due_projects(orch)
        except Exception as exc:
            print(f"sync timer: {exc!r}", file=sys.stderr)
            return []
        started = []
        tick = new_tick()
        for name in names:
            with self.guard:
                if name in self.running:
                    continue
                self.running.add(name)
            args = (orch.store, name, tick)
            threading.Thread(target=self._one, args=args, daemon=True).start()
            started.append(name)
        return started

    def _one(self, store: Store, name: str, tick: str | None = None) -> None:
        def started(proc: subprocess.Popen) -> None:
            with self.guard:
                self.children[name] = proc
            if self.stop_event.is_set():  # stopped while it was starting
                with contextlib.suppress(ProcessLookupError, PermissionError):
                    os.killpg(proc.pid, signal.SIGKILL)

        try:
            run_child(store, name, started=started, tick=tick)
        except Exception as exc:
            print(f"sync {name}: {exc!r}", file=sys.stderr)
        finally:
            with self.guard:
                self.running.discard(name)
                self.children.pop(name, None)


def wait_idle(timer: Timer, seconds: float) -> bool:
    """Whether the timer's children all ended within `seconds` (tests)."""
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        with timer.guard:
            if not timer.running:
                return True
        time.sleep(0.05)
    return False
