"""The project profile: `.orch/project.toml` in a project's main checkout, its checks, its
canonical hash, the owner's approval of it (table `project_profiles`) and the profile that
applies (docs/project-environments-design.md, phase 1).

The file is read from the main checkout (`Project.path`), never from a worktree, like
`.orch/loadout.toml`, so an untracked file works. `check` validates it against the schema:
wrong types and values are errors, keys this version does not know are reported and kept,
and TOML date and time values are refused (no key needs one).

The **canonical form** is the parsed TOML as JSON, keys sorted, no whitespace, UTF-8, so that
a formatter, a comment or a reordered table changes nothing; its sha256 identifies the
profile. An approval records that hash, the canonical content, the key paths this version
understood (`known_keys`), the Spartito version and the `pins` (discovery.py): the canonical
hash and content of each approved MCP server entry and mapped agent definition. Only the
latest approval counts: a new one revokes the one before, and reverting the file to an older
approved text does not revive it; `revoke` drops it without approving another.

What applies (`status`, `effective`): the file when its hash equals the latest approval's,
else the approved content from the database, and the project is in drift. Keys unknown at
approval that this version knows are held back until approved again (`reapprove`), and the
rest goes on; so is a role mapping approved without the pinned definitions it runs
(an approval from before they were pinned). What a mapped role runs is bindings.py's.

A **proposal** (propose_project_profile, core/profiles.py) is a row in state `proposed` with
an open decision; the owner's answer approves it (the row becomes the approval), or rejects it.
A newer proposal supersedes it.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
import sqlite3
import time
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

from . import __version__, board, config, providers, sources
from .providers import scan
from .sources import credentials
from .store import Store, now

FILENAME = "project.toml"
MAX_BYTES = 64 * 1024
SCHEMA_VERSION = 1
SUMMARY_CHARS = 600
PATTERN_CHARS = 200
# Nesting of tables and arrays a profile may have (the schema needs 5): deeper data is
# refused before anything walks it, so no check recurses into a hostile file.
MAX_DEPTH = 32

# The states of a project's profile (§9 of the design). PROPOSED: a proposal waits for the
# owner, and nothing is approved.
NONE, UNAPPROVED, PROPOSED, APPROVED, DRIFT, REAPPROVE = (
    "none",
    "unapproved",
    "proposed",
    "approved",
    "drift",
    "reapprove",
)
# Shown by list_projects for a profile whose status could not be read at all (an error).
UNAVAILABLE = "unavailable"
# What approving a profile that names MCP servers grants (§11's residual risk), shown with
# every grant of a server: the decision, `profile show`, `profile approve`, the Profile tab.
SERVER_RISK = (
    "Approving gives the project's agents these MCP servers: each one runs with the agent's"
    " rights. A command (stdio) server runs on this machine as you, with your files, your"
    " network and the environment it is given; a URL (http) server receives the agent's tool"
    " calls. The entry is pinned, but code its command runs from the repository (such as"
    " `node scripts/server.js`) is not: approve only servers you trust."
)
# The states of a row of project_profiles.
ROW_APPROVED, ROW_REVOKED = "approved", "revoked"
ROW_PROPOSED, ROW_REJECTED, ROW_SUPERSEDED = "proposed", "rejected", "superseded"
# Why the file does not apply although there is an approval.
CHANGED, MISSING_FILE, INVALID = "changed", "missing", "invalid"

ENVIRONMENT_KEYS = ("rules", "skills", "commands", "agents", "mcp_servers")
CONVENTION_KEYS = ("branch", "base", "pull_requests", "upstream_updates", "checks")
MISSING = ("builtin", "portable", "refuse")
UNMAPPABLE = ("lead", "orchestrator")
SOURCE_KEYS = ("name", "kind", "poll", "credential", "select", "status_map")
# The source kinds and their own keys are the adapters' (sources.REGISTRY): the built-in
# ones and those ORCH_SOURCES registers.
COLUMN_KEYS = ("id", "title", "status", "description", "url")
REFS = ("base", "checkout")
ON_REMOVED = ("keep", "delete")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
SLOT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
POLL_RE = re.compile(r"^([1-9][0-9]*)([smh])$")
PLAIN_KEY = re.compile(r"^[A-Za-z0-9_-]+$")

Key = tuple[str | int, ...]


def path_of(project_path: str | Path) -> Path:
    return Path(project_path) / ".orch" / FILENAME


def render(key: Key) -> str:
    """A key path as shown and stored: `sources[0].path`, `roles.worker.claude`."""
    text = ""
    for part in key:
        if isinstance(part, int):
            text += f"[{part}]"
        else:
            name = part if PLAIN_KEY.match(part) else json.dumps(part, ensure_ascii=False)
            text += f".{name}" if text else name
    return text


def _toml_value(value: Any) -> Any:
    if isinstance(value, dt.datetime | dt.date | dt.time):
        return {"$toml-datetime": value.isoformat()}
    raise TypeError(f"not serialisable: {type(value).__name__}")


def canonical(data: Any) -> bytes:
    """The canonical form of parsed TOML: JSON with sorted keys, no whitespace, UTF-8; date
    and time values as {"$toml-datetime": "<isoformat>"} (the profile refuses them)."""
    text = json.dumps(
        data,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=_toml_value,
    )
    return text.encode("utf-8")


def digest(data: Any) -> str:
    return hashlib.sha256(canonical(data)).hexdigest()


def canonical_markdown(text: str) -> bytes:
    """A Markdown agent definition's canonical form: the frontmatter as canonical JSON, a
    newline, the body with \\r\\n as \\n and its trailing whitespace removed."""
    meta, body, _ = scan.frontmatter(text)
    body = body.replace("\r\n", "\n").rstrip()
    return canonical(meta) + b"\n" + body.encode("utf-8")


def canonical_toml(text: str) -> bytes | None:
    """A Codex agent definition's canonical form: the parsed TOML as canonical JSON."""
    data = scan.parse_toml(text)
    return None if data is None else canonical(data)


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# -- the checks -------------------------------------------------------------


@dataclass
class Check:
    """What checking a parsed profile found: errors, the keys this version does not know
    (reported, not fatal) and those it does, as key paths."""

    errors: list[str] = field(default_factory=list)
    unknown: dict[str, Key] = field(default_factory=dict)
    known: dict[str, Key] = field(default_factory=dict)

    def error(self, key: Key, message: str) -> None:
        self.errors.append(f"{render(key)}: {message}" if key else message)

    def take(self, key: Key) -> None:
        self.known[render(key)] = key

    def foreign(self, key: Key) -> None:
        self.unknown[render(key)] = key


def _datetimes(value: Any, key: Key, found: list[Key]) -> None:
    if isinstance(value, dt.datetime | dt.date | dt.time):
        found.append(key)
    elif isinstance(value, dict):
        for name, inner in value.items():
            _datetimes(inner, (*key, name), found)
    elif isinstance(value, list):
        for n, inner in enumerate(value):
            _datetimes(inner, (*key, n), found)


def _is_str(check: Check, key: Key, value: Any, empty: bool = False) -> bool:
    if not isinstance(value, str) or (not empty and not value.strip()):
        check.error(key, "must be a non-empty string")
        return False
    return True


def _is_table(check: Check, key: Key, value: Any) -> bool:
    if not isinstance(value, dict):
        check.error(key, "must be a table")
        return False
    return True


def _strings(check: Check, key: Key, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        check.error(key, "must be a list of non-empty strings")
        return []
    return value


def _relative(check: Check, key: Key, value: str) -> None:
    """A path inside the repository: relative, without `..`."""
    path = PurePosixPath(value.replace("\\", "/"))
    if path.is_absolute() or ".." in path.parts or re.match(r"^[A-Za-z]:", value):
        check.error(key, f"{value!r} must be a relative path inside the repository, without ..")


def _environment(check: Check, table: dict[str, Any]) -> None:
    for name, value in table.items():
        key = ("environment", name)
        if name not in ENVIRONMENT_KEYS:
            check.foreign(key)
            continue
        check.take(key)
        for item in _strings(check, key, value):
            if name != "mcp_servers":
                _relative(check, key, item)


def _conventions(check: Check, table: dict[str, Any]) -> None:
    for name, value in table.items():
        key = ("conventions", name)
        if name not in CONVENTION_KEYS:
            check.foreign(key)
            continue
        check.take(key)
        _is_str(check, key, value)


def _roles(check: Check, table: dict[str, Any]) -> None:
    known_providers = {"claude", "codex", "opencode", *providers.PROVIDERS}
    for slot, mapping in table.items():
        key = ("roles", slot)
        if slot in UNMAPPABLE:
            check.error(key, f"the {slot} role cannot be mapped")
            continue
        if not SLOT_RE.match(slot):
            check.error(key, "a role name is lowercase letters, digits, - and _")
            continue
        check.take(key)
        if not _is_table(check, key, mapping):
            continue
        for name, value in mapping.items():
            inner = (*key, name)
            if name == "missing":
                check.take(inner)
                if value not in MISSING:
                    check.error(inner, f"must be one of: {', '.join(MISSING)}")
            elif name in known_providers:
                check.take(inner)
                if not isinstance(value, str) or not NAME_RE.match(value):
                    check.error(inner, "must be an agent definition's name (no path)")
            else:
                check.foreign(inner)


def _poll(check: Check, key: Key, value: Any) -> None:
    match = POLL_RE.match(value) if isinstance(value, str) else None
    if not match:
        check.error(key, 'must be a duration such as "30m" or "1h" (s, m or h)')
        return
    seconds = int(match[1]) * {"s": 1, "m": 60, "h": 3600}[match[2]]
    if seconds < 60:
        check.error(key, "must be at least 1m")


def _columns(check: Check, key: Key, value: Any) -> None:
    if not _is_table(check, key, value):
        return
    for name in ("id", "title", "status"):
        if name not in value:
            check.error(key, f"needs `{name}`")
    for name, column in value.items():
        inner = (*key, name)
        if name not in COLUMN_KEYS:
            check.foreign(inner)
            continue
        check.take(inner)
        if name == "description" and isinstance(column, list):
            _strings(check, inner, column)
        else:
            _is_str(check, inner, column)


def _adapter_key(check: Check, key: Key, name: str, value: Any) -> None:
    if name == "path":
        if _is_str(check, key, value):
            _relative(check, key, value)
    elif name == "ref":
        if value not in REFS:
            check.error(key, f"must be one of: {', '.join(REFS)}")
    elif name == "columns":
        _columns(check, key, value)
    elif name == "pattern":
        if _is_str(check, key, value):
            if len(value) > PATTERN_CHARS:
                check.error(key, f"is too long ({len(value)} chars; at most {PATTERN_CHARS})")
            else:
                try:
                    re.compile(value)
                except re.error as exc:
                    check.error(key, f"is not a valid regular expression: {exc}")
    elif name == "url" and _is_str(check, key, value) and not value.startswith("https://"):
        check.error(key, "must be an https:// URL")


def _source(check: Check, n: int, source: Any, names: set[str]) -> None:
    key: Key = ("sources", n)
    if not _is_table(check, key, source):
        return
    kind = source.get("kind")
    adapter = sources.get(kind) if isinstance(kind, str) else None
    own = sources.own_keys(kind) if adapter is not None else ()
    for name in ("name", "kind"):
        if name not in source:
            check.error(key, f"needs `{name}`")
    if isinstance(kind, str) and adapter is None:
        known = ", ".join(sources.kinds())
        check.error((*key, "kind"), f"unknown kind {kind!r} (known: {known})")
    elif kind is not None and not isinstance(kind, str):
        check.error((*key, "kind"), "must be a string")
    if adapter is not None:
        try:
            found = adapter.validate(source)
        except Exception as exc:  # a plugin's bug is the profile's error, not a crash
            found = [f"the {kind} adapter could not check it: {type(exc).__name__}"]
        for message in found if isinstance(found, list) else []:
            check.error(key, str(message))
    for name, value in source.items():
        inner = (*key, name)
        if name not in SOURCE_KEYS and name not in own:
            check.foreign(inner)
            continue
        check.take(inner)
        if name == "name":
            if not isinstance(value, str) or not NAME_RE.match(value):
                check.error(inner, "must be a short name: letters, digits, ., - and _")
            elif value in names:
                check.error(inner, f"source {value!r} is named twice")
            else:
                names.add(value)
        elif name == "poll":
            _poll(check, inner, value)
        elif name == "credential":
            if not isinstance(value, str) or not NAME_RE.match(value):
                check.error(inner, "must be a credential's name, never its value")
        elif name == "select":
            _is_table(check, inner, value)  # the adapter's own: opaque here
        elif name == "status_map":
            if _is_table(check, inner, value):
                for status, state in value.items():
                    if state not in board.STATES:
                        check.error(
                            (*inner, status),
                            f"must be a board state ({', '.join(board.STATES)})",
                        )
        elif name != "kind":
            _adapter_key(check, inner, name, value)


def _board(check: Check, table: dict[str, Any], names: set[str]) -> None:
    def named(key: Key, value: Any) -> None:
        for item in _strings(check, key, value):
            if item not in names:
                check.error(key, f"names no source {item!r}")

    for name, value in table.items():
        key = ("board", name)
        if name not in ("states", "precedence", "on_removed"):
            check.foreign(key)
            continue
        check.take(key)
        if name == "precedence":
            named(key, value)
        elif name == "on_removed":
            if value not in ON_REMOVED:
                check.error(key, f"must be one of: {', '.join(ON_REMOVED)}")
        elif _is_table(check, key, value):
            for state, mirrors in value.items():
                inner = (*key, state)
                if state not in board.STATES:
                    check.error(inner, f"is not a board state ({', '.join(board.STATES)})")
                elif mirrors != "local":
                    named(inner, mirrors)


def check(data: dict[str, Any]) -> Check:
    """Check a parsed profile against the schema (version 1)."""
    found = Check()
    stamps: list[Key] = []
    _datetimes(data, (), stamps)
    for key in stamps:
        found.error(key, "TOML date and time values are not allowed in a profile")
    if "version" not in data:
        found.error((), "`version` is missing (version = 1)")
    names: set[str] = set()
    sources = data.get("sources")
    for name, value in data.items():
        key = (name,)
        if name == "version":
            found.take(key)
            if type(value) is not int or value != SCHEMA_VERSION:
                found.error(key, f"must be {SCHEMA_VERSION}")
        elif name == "summary":
            found.take(key)
            if _is_str(found, key, value, empty=True) and len(value) > SUMMARY_CHARS:
                found.error(key, f"is too long ({len(value)} chars; at most {SUMMARY_CHARS})")
        elif name in ("environment", "conventions", "roles", "board"):
            found.take(key)
            if not _is_table(found, key, value):
                continue
            if name == "environment":
                _environment(found, value)
            elif name == "conventions":
                _conventions(found, value)
            elif name == "roles":
                _roles(found, value)
        elif name == "sources":
            found.take(key)
            if not isinstance(sources, list):
                found.error(key, "must be an array of tables ([[sources]])")
                continue
            for n, source in enumerate(sources):
                _source(found, n, source, names)
        else:
            found.foreign(key)
    if isinstance(data.get("board"), dict):
        _board(found, data["board"], names)
    return found


# -- the file ---------------------------------------------------------------


@dataclass
class File:
    """The profile file of a main checkout, read and checked. `data` and `sha256` are None
    when it is missing or cannot be parsed; `errors` says why it cannot be approved."""

    path: Path
    exists: bool
    text: str | None = None
    data: dict[str, Any] | None = None
    sha256: str | None = None
    errors: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    known: list[str] = field(default_factory=list)

    @property
    def valid(self) -> bool:
        return self.exists and self.data is not None and not self.errors


def _depth(data: Any) -> int:
    """How deeply tables and arrays nest in `data`, without recursion."""
    deepest, todo = 0, [(data, 0)]
    while todo:
        value, depth = todo.pop()
        if isinstance(value, dict | list):
            depth += 1
            deepest = max(deepest, depth)
            if depth <= MAX_DEPTH:
                inner = value.values() if isinstance(value, dict) else value
                todo.extend((item, depth) for item in inner)
    return deepest


def parse(text: str, path: Path | None = None) -> File:
    """Parse and check a profile's text. Never raises for what the text holds: a file the
    parser cannot take (invalid TOML, nesting deep enough to exhaust its recursion) or nests
    deeper than MAX_DEPTH is an error of the file."""
    file = File(path or Path(FILENAME), True, text)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        file.errors.append(f"invalid TOML: {exc}")
        return file
    except Exception as exc:  # RecursionError on deep nesting, or anything else of the parser
        file.errors.append(f"cannot parse: {type(exc).__name__} (nested too deeply?)")
        return file
    if _depth(data) > MAX_DEPTH:
        file.errors.append(f"nested too deeply (at most {MAX_DEPTH} levels)")
        return file
    found = check(data)
    file.data, file.sha256 = data, digest(data)
    file.errors, file.unknown, file.known = found.errors, sorted(found.unknown), sorted(found.known)
    return file


def read(project_path: str | Path) -> File:
    """The profile file of a main checkout (`<path>/.orch/project.toml`), checked."""
    path = path_of(project_path)
    if not path.is_file():
        return File(path, False)
    try:
        with path.open("rb") as handle:  # never more than one byte past the limit
            raw = handle.read(MAX_BYTES + 1)
    except OSError as exc:
        return File(path, True, errors=[f"cannot read: {exc}"])
    if len(raw) > MAX_BYTES:
        return File(path, True, errors=[f"too large (more than {MAX_BYTES} bytes)"])
    try:
        text = raw.decode("utf-8-sig")  # a byte order mark is accepted and not hashed
    except UnicodeDecodeError as exc:
        return File(path, True, errors=[f"not UTF-8: {exc}"])
    return parse(text, path)


# -- approvals --------------------------------------------------------------


@dataclass
class Approval:
    """A row of project_profiles."""

    id: int
    project: str
    state: str
    content: str  # the canonical form (JSON)
    sha256: str
    text: str | None = None  # the file's text as approved
    pins: str = "{}"
    known_keys: str = "[]"
    version: str | None = None
    created_at: str = ""
    approved_at: str | None = None
    revoked_at: str | None = None
    decision_id: int | None = None
    drift_seen: str | None = None  # JSON list: the drift last reported (discovery.py)

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Approval:
        data = dict(row)
        names = cls.__dataclass_fields__
        return cls(**{key: value for key, value in data.items() if key in names})

    @property
    def data(self) -> dict[str, Any]:
        return json.loads(self.content)

    @property
    def known(self) -> set[str]:
        return set(json.loads(self.known_keys or "[]"))

    @property
    def pinned(self) -> dict[str, Any]:
        try:
            pins = json.loads(self.pins or "{}")
        except ValueError:
            return {}
        return pins if isinstance(pins, dict) else {}

    @property
    def seen(self) -> set[str]:
        try:
            return set(json.loads(self.drift_seen or "[]"))
        except ValueError, TypeError:
            return set()


def grants_servers(pinned: dict[str, Any]) -> bool:
    """Whether pins hold an MCP server entry (SERVER_RISK applies)."""
    return any(str(key).startswith("mcp:") for key in pinned.get("entries") or {})


def latest(store: Store, project: str) -> Approval | None:
    """The approval that counts: the project's latest, unless it was revoked."""
    with store.connection() as conn:
        row = conn.execute(
            "SELECT * FROM project_profiles WHERE project = ? AND state = ?"
            " ORDER BY id DESC LIMIT 1",
            (project, ROW_APPROVED),
        ).fetchone()
    return Approval.from_row(row) if row else None


def history(store: Store, project: str) -> list[Approval]:
    with store.connection() as conn:
        rows = conn.execute(
            "SELECT * FROM project_profiles WHERE project = ? ORDER BY id", (project,)
        ).fetchall()
    return [Approval.from_row(row) for row in rows]


def _row(conn: sqlite3.Connection, row_id: int | None) -> Approval:
    row = conn.execute("SELECT * FROM project_profiles WHERE id = ?", (row_id,)).fetchone()
    return Approval.from_row(row)


def approve(store: Store, project: str, file: File, pins: dict[str, Any] | None = None) -> Approval:
    """Approve a valid profile with its pins, revoking every earlier approval of the
    project, in one transaction. Raises ValueError for a file that is missing or has
    errors."""
    if not file.exists:
        raise ValueError(f"there is no profile file ({file.path})")
    if not file.valid or file.data is None or file.sha256 is None:
        raise ValueError("the profile has errors: " + "; ".join(file.errors))
    stamp = now()
    with store.transaction() as conn:
        conn.execute(
            "UPDATE project_profiles SET state = ?, revoked_at = ? WHERE project = ? AND state = ?",
            (ROW_REVOKED, stamp, project, ROW_APPROVED),
        )
        cursor = conn.execute(
            "INSERT INTO project_profiles (project, state, content, sha256, text, pins,"
            " known_keys, version, created_at, approved_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project,
                ROW_APPROVED,
                canonical(file.data).decode("utf-8"),
                file.sha256,
                file.text,
                json.dumps(pins or {}, sort_keys=True, ensure_ascii=False),
                json.dumps(file.known),
                __version__,
                stamp,
                stamp,
            ),
        )
        approved = _row(conn, cursor.lastrowid)
        credentials.bind(conn, project, approved.id, file.data)
    forget()
    return approved


def proposal(store: Store, project: str) -> Approval | None:
    """The proposal that waits for the owner: the project's latest row in state proposed
    whose decision is still open (one withdrawn or gone leaves it waiting for nothing)."""
    with store.connection() as conn:
        row = conn.execute(
            "SELECT p.* FROM project_profiles p JOIN decisions d ON d.id = p.decision_id"
            " WHERE p.project = ? AND p.state = ? AND d.state = 'open'"
            " ORDER BY p.id DESC LIMIT 1",
            (project, ROW_PROPOSED),
        ).fetchone()
    return Approval.from_row(row) if row else None


def of_decision(store: Store, decision_id: int) -> Approval | None:
    """The proposal a decision asks about, None when it asks about none."""
    with store.connection() as conn:
        row = conn.execute(
            "SELECT * FROM project_profiles WHERE decision_id = ? ORDER BY id DESC LIMIT 1",
            (decision_id,),
        ).fetchone()
    return Approval.from_row(row) if row else None


def propose(
    store: Store, project: str, file: File, pins: dict[str, Any]
) -> tuple[Approval, list[int]]:
    """Store a valid profile as the project's proposal, superseding the proposals before;
    the new row and the decisions of the superseded ones (to withdraw). Raises ValueError
    for a profile with errors."""
    if not file.valid or file.data is None or file.sha256 is None:
        raise ValueError("the profile has errors: " + "; ".join(file.errors))
    with store.transaction() as conn:
        older = conn.execute(
            "SELECT decision_id FROM project_profiles WHERE project = ? AND state = ?",
            (project, ROW_PROPOSED),
        ).fetchall()
        conn.execute(
            "UPDATE project_profiles SET state = ? WHERE project = ? AND state = ?",
            (ROW_SUPERSEDED, project, ROW_PROPOSED),
        )
        cursor = conn.execute(
            "INSERT INTO project_profiles (project, state, content, sha256, text, pins,"
            " known_keys, version, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                project,
                ROW_PROPOSED,
                canonical(file.data).decode("utf-8"),
                file.sha256,
                file.text,
                json.dumps(pins, sort_keys=True, ensure_ascii=False),
                json.dumps(file.known),
                __version__,
                now(),
            ),
        )
        row = _row(conn, cursor.lastrowid)
    return row, [r["decision_id"] for r in older if r["decision_id"] is not None]


def set_decision(store: Store, row_id: int, decision_id: int) -> None:
    with store.connection() as conn:
        conn.execute(
            "UPDATE project_profiles SET decision_id = ? WHERE id = ?", (decision_id, row_id)
        )


def drop_proposal(store: Store, row_id: int) -> None:
    """Delete a proposal whose decision could not be opened."""
    with store.connection() as conn:
        conn.execute(
            "DELETE FROM project_profiles WHERE id = ? AND state = ?", (row_id, ROW_PROPOSED)
        )


def approve_proposal(
    store: Store,
    row_id: int,
    pins: dict[str, Any],
    during: Callable[[], None] | None = None,
) -> Approval:
    """Make a proposal the approval that counts, with `pins`, revoking the one before.
    `during`: called inside the transaction once the rows are written; what it raises rolls
    the approval back. Raises ValueError when it is no longer a proposal."""
    stamp = now()
    with store.transaction() as conn:
        row = _row(conn, row_id)
        if row.state != ROW_PROPOSED:
            raise ValueError(f"the proposal is {row.state}")
        conn.execute(
            "UPDATE project_profiles SET state = ?, revoked_at = ? WHERE project = ? AND state = ?",
            (ROW_REVOKED, stamp, row.project, ROW_APPROVED),
        )
        conn.execute(
            "UPDATE project_profiles SET state = ?, approved_at = ?, pins = ? WHERE id = ?",
            (ROW_APPROVED, stamp, json.dumps(pins, sort_keys=True, ensure_ascii=False), row_id),
        )
        approved = _row(conn, row_id)
        credentials.bind(conn, row.project, row_id, approved.data)
        if during is not None:
            during()
    forget()
    return approved


def reject_proposal(store: Store, row_id: int) -> None:
    with store.connection() as conn:
        conn.execute(
            "UPDATE project_profiles SET state = ? WHERE id = ? AND state = ?",
            (ROW_REJECTED, row_id, ROW_PROPOSED),
        )


def set_seen(store: Store, row_id: int, seen: list[str]) -> None:
    """Record the drift an approval was last found in (discovery.py)."""
    with store.connection() as conn:
        conn.execute(
            "UPDATE project_profiles SET drift_seen = ? WHERE id = ?",
            (json.dumps(sorted(seen), ensure_ascii=False), row_id),
        )


def revoke(store: Store, project: str) -> Approval | None:
    """Revoke the approval that counts; the one revoked, None when there was none."""
    with store.transaction() as conn:
        row = conn.execute(
            "SELECT * FROM project_profiles WHERE project = ? AND state = ?"
            " ORDER BY id DESC LIMIT 1",
            (project, ROW_APPROVED),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE project_profiles SET state = ?, revoked_at = ? WHERE project = ? AND state = ?",
            (ROW_REVOKED, now(), project, ROW_APPROVED),
        )
    forget()
    return Approval.from_row(row)


def delete_project(store: Store, project: str) -> int:
    """Delete every row of the project (it is removed, or registered again under a name an
    older version left rows of), its credential bindings with them (the credentials stay);
    how many approvals."""
    with store.transaction() as conn:
        credentials.delete_project(conn, project)
        return conn.execute("DELETE FROM project_profiles WHERE project = ?", (project,)).rowcount


# -- what applies -----------------------------------------------------------


def _without(data: dict[str, Any], keys: list[Key]) -> dict[str, Any]:
    """A deep copy of `data` without the values at `keys`."""
    copy = json.loads(canonical(data))
    for key in sorted(keys, key=len, reverse=True):
        node: Any = copy
        for part in key[:-1]:
            try:
                node = node[part]
            except KeyError, IndexError, TypeError:
                node = None
                break
        if isinstance(node, dict):
            node.pop(key[-1], None)
    return copy


@dataclass
class Status:
    """A project's profile as it stands: its state, the file, the approval that counts, what
    applies (`applies`: "file", "approval" or None) and the profile that does."""

    project: str
    state: str
    file: File
    approval: Approval | None = None
    applies: str | None = None
    drift: str | None = None  # CHANGED, MISSING_FILE or INVALID
    held: list[str] = field(default_factory=list)  # known now, unknown when approved
    unknown: list[str] = field(default_factory=list)  # of what applies
    profile: dict[str, Any] | None = None
    proposal: Approval | None = None  # waiting for the owner's decision

    def to_dict(self) -> dict[str, Any]:
        """Everything about it, for get_project_profile and the CLI."""
        approval = self.approval
        reply: dict[str, Any] = {
            "project": self.project,
            "state": self.state,
            "file": {
                "path": str(self.file.path),
                "exists": self.file.exists,
                "sha256": self.file.sha256,
                "errors": self.file.errors,
                "unknown_keys": self.file.unknown,
            },
            "approval": (
                {
                    "sha256": approval.sha256,
                    "approved_at": approval.approved_at,
                    "version": approval.version,
                    "pins": {
                        key: {"path": pin.get("path"), "sha256": pin.get("sha256")}
                        for key, pin in (approval.pinned.get("entries") or {}).items()
                    },
                    "unpinned": approval.pinned.get("missing") or [],
                    "server_risk": SERVER_RISK if grants_servers(approval.pinned) else None,
                }
                if approval
                else None
            ),
            "applies": self.applies,
            "drift": self.drift,
            "held_keys": self.held,
            "unknown_keys": self.unknown,
            "profile": self.profile,
            "proposal": (
                {
                    "id": self.proposal.id,
                    "sha256": self.proposal.sha256,
                    "created_at": self.proposal.created_at,
                    "decision_id": self.proposal.decision_id,
                    "text": self.proposal.text,
                    "grants": self.proposal.pinned.get("entries") or {},
                    "unpinned": self.proposal.pinned.get("missing") or [],
                    "server_risk": (SERVER_RISK if grants_servers(self.proposal.pinned) else None),
                }
                if self.proposal
                else None
            ),
        }
        return reply

    def summary(self) -> dict[str, Any]:
        """The compact form list_projects shows: state, and of what applies the summary,
        the mapped roles with their providers and the sources' names."""
        reply: dict[str, Any] = {"state": self.state}
        profile = self.profile
        if not profile:
            return reply
        if profile.get("summary"):
            reply["summary"] = profile["summary"]
        roles = profile.get("roles") or {}
        mapped = {
            slot: sorted(name for name in mapping if name != "missing")
            for slot, mapping in roles.items()
            if isinstance(mapping, dict)
        }
        if mapped:
            reply["roles"] = mapped
        sources = [{"name": s.get("name")} for s in profile.get("sources") or []]
        if sources:
            reply["sources"] = sources
        return reply


def status(store: Store, project: str, project_path: str | Path) -> Status:
    """The project's profile: the file in its main checkout against its latest approval."""
    file = read(project_path)
    approval = latest(store, project)
    waiting = proposal(store, project)
    if approval is None:
        state = PROPOSED if waiting else UNAPPROVED if file.exists else NONE
        return Status(project, state, file, proposal=waiting)
    if file.valid and file.sha256 == approval.sha256 and file.data is not None:
        applies, data, drift = "file", file.data, None
    else:
        applies, data = "approval", approval.data
        drift = MISSING_FILE if not file.exists else INVALID if not file.valid else CHANGED
    now_known = check(data)
    held = [name for name in now_known.known if name not in approval.known]
    unknown = sorted(now_known.unknown)
    drop = [now_known.known[name] for name in held] + list(now_known.unknown.values())
    if _maps_roles(data) and "entries" not in approval.pinned and "roles" not in held:
        # An approval from before definitions were pinned (phase 1): what a mapped role runs
        # is the pinned content, and it has none. Its mapping waits for a new approval.
        held.append("roles")
        drop.append(("roles",))
    for n in credentials.unbound(store, project, approval.id, data):
        # A source's credential its approval did not bind (an approval from before they
        # were bound, phase 6): the source runs without it, so fails, until approved again.
        key: Key = ("sources", n, "credential")
        if render(key) not in held:
            held.append(render(key))
            drop.append(key)
    state = REAPPROVE if held else DRIFT if drift else APPROVED
    return Status(
        project,
        state,
        file,
        approval,
        applies,
        drift,
        sorted(held),
        unknown,
        _without(data, drop),
        waiting,
    )


def _maps_roles(data: dict[str, Any]) -> bool:
    """Whether a profile maps a role to a definition of any provider."""
    roles = data.get("roles")
    return isinstance(roles, dict) and any(
        isinstance(table, dict) and any(key != "missing" for key in table)
        for table in roles.values()
    )


def effective(store: Store, project: str, project_path: str | Path) -> dict[str, Any] | None:
    """The profile that applies to the project, None when none does."""
    return status(store, project, project_path).profile


# -- by a project's path, per process ------------------------------------------------

# roles.load() knows a project only by its path. The status of the project registered at a
# path is kept for CACHE_SECONDS per process (a runner lives for one turn; the MCP server and
# the dashboard for long), and dropped at once when this process approves or revokes.
CACHE_SECONDS = 2.0
_cache: dict[tuple[str, str], tuple[float, Status | None]] = {}
_stores: dict[str, Store] = {}


def forget() -> None:
    """Drop the per-process cache of for_path (an approval or revocation changed it)."""
    _cache.clear()


def _same(a: str | Path, b: str | Path) -> bool:
    try:
        return Path(a).resolve() == Path(b).resolve()
    except OSError, RuntimeError:
        return str(a) == str(b)


def for_path(project_path: str | Path) -> Status | None:
    """The profile status of the project registered at `project_path`, None when no project
    is registered there."""
    db = config.db_path()
    key = (str(db), str(project_path))
    clock = time.monotonic()
    hit = _cache.get(key)
    if hit is not None and clock - hit[0] < CACHE_SECONDS:
        return hit[1]
    store = _stores.get(str(db))
    if store is None:
        store = _stores[str(db)] = Store(db)
    project = next((p for p in store.list_projects() if _same(p.path, project_path)), None)
    found = status(store, project.name, project.path) if project else None
    _cache[key] = (clock, found)
    return found
