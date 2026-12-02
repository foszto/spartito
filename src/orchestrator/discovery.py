"""A project's environment as its own files define it: discovery, the pins of an approved
profile and drift (docs/project-environments-design.md, §4).

**Discovery** (`scan`) reads the main checkout and runs nothing from the repository: each
provider's optional `discover(path)` (providers/scan.py holds the bounded, contained reads
they share) lists agent definitions, skills, commands, rules files, MCP servers and hooks;
this module adds task-file candidates (Markdown files with a table), the base branch and the
recent branches, and marks each item **tracked** (committed on the base branch, so present
in worktrees) or **checkout only**. It keeps names, paths, keys and table headers, never
contents.

**Pins** (`pins`) are recorded when a profile is approved: for each MCP server the profile
names (`environment.mcp_servers`) and each agent definition its roles map, the canonical
hash and the content, in the canonical forms of §4 (a Markdown definition: its frontmatter
as canonical JSON, a newline, the body with `\\r\\n` as `\\n` and its trailing whitespace
removed; a TOML definition: the parsed TOML as canonical JSON; a JSON entry: the entry as
canonical JSON). They also keep the inventory's ids, so that what is new since is seen.

**Drift** (`drift`) compares the project with its approval: the file (profiles.status), each
pin (changed, vanished, or found now where none was), new definitions, skills, commands or
servers, and the task sources' files and columns. `quick` checks the file and the pins only,
skipping a pinned file whose size and mtime are as pinned, within a time budget: the check
at the start of a lead's turn (`lead_turn_check`), which raises one decision per new drift.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import config, decisions, git, profiles, providers
from .models import Agent, Project
from .providers import scan
from .sources.markdown import heading, row, rule_row
from .store import Store

PINS_VERSION = 1
GIT_SECONDS = 5.0  # each git command of a scan or a full drift check
LEAD_CHECK_SECONDS = 1.0  # the budget of the check at the start of a lead's turn
TASK_DIRS = ("", "docs", "doc", "tasks", ".github")  # where task files are looked for
MAX_TABLES = 5  # table headers kept per task file
MAX_BRANCHES = 10
SOURCE_FILE_BYTES = 1024 * 1024  # a task source's file (§8)
# The kinds whose new items count as drift ("new definitions, skills, commands or servers").
WATCHED = (scan.AGENT, scan.SKILL, scan.COMMAND, scan.MCP_SERVER)

# Markdown is read with string methods, in one pass per line: no regular expression that
# could backtrack on a hostile file. A line longer than this is skipped.
MAX_LINE_CHARS = scan.MAX_LINE_CHARS


# -- discovery --------------------------------------------------------------


def provider_inventory(project_path: str | Path) -> scan.Inventory:
    """What every registered provider's `discover` finds (a provider without one adds
    nothing; one that fails adds a note)."""
    found = scan.Inventory()
    for name, provider in providers.PROVIDERS.items():
        discover: Callable[[str | Path], scan.Inventory] | None = getattr(
            provider, "discover", None
        )
        if discover is None:
            continue
        try:
            found.extend(discover(project_path))
        except Exception as exc:  # a plugin's discover: its failure is a note, never fatal
            found.note(f"{name}: discovery failed: {type(exc).__name__}: {exc}"[:300])
    return found


def tables(text: str) -> list[dict[str, Any]]:
    """The Markdown tables of a text: each with the heading above it and its header cells,
    at most MAX_TABLES. Lines longer than MAX_LINE_CHARS are skipped."""
    found: list[dict[str, Any]] = []
    under = None
    lines = text.splitlines()
    for n, line in enumerate(lines[:-1]):
        if len(line) > MAX_LINE_CHARS:
            continue
        title = heading(line)
        if title is not None:
            under = title
            continue
        cells = row(line)
        following = lines[n + 1]
        if cells is not None and len(following) <= MAX_LINE_CHARS and rule_row(following):
            found.append({"heading": under, "columns": cells})
            if len(found) >= MAX_TABLES:
                break
    return found


def task_files(root: Path, inventory: scan.Inventory) -> None:
    """Task-file candidates: the Markdown files of the repository's root and of TASK_DIRS
    that have a table, with the tables' headings and header cells."""
    for folder in TASK_DIRS:
        if folder:
            paths = scan.listing(root, folder, inventory, ".md")
        else:
            try:
                names = sorted(path.name for path in root.iterdir())[: scan.MAX_LISTED]
            except OSError:
                names = []
            paths = [name for name in names if name.endswith(".md")]
        for path in paths:
            text = scan.read_text(root, path, inventory)
            found = tables(text) if text else []
            if found:
                name = Path(path).name
                inventory.add(scan.Item(scan.TASK_FILE, name, path, headers=found))


def mark_tracked(root: Path, base: str, inventory: scan.Inventory) -> bool:
    """Mark each item tracked (committed at `base`) or checkout only; False when git
    cannot tell (they stay unknown).

    An item reached through a link inside the repository (`.claude` linked to
    `config/claude`) is looked up at its target, since git keeps the link as a link and does
    not follow it; it is tracked when the target and every link along the way are."""
    real = {item.path: scan.through_links(root, item.path) for item in inventory.items}
    paths = sorted(
        {path for target, links in filter(None, real.values()) for path in (target, *links)}
    )
    found = git.committed(root, base, paths, GIT_SECONDS) if paths else set()
    if found is None:
        inventory.note(f"cannot tell what is committed on {base}")
        return False
    for item in inventory.items:
        where = real[item.path]
        item.tracked = where is not None and all(p in found for p in (where[0], *where[1]))
    return True


@dataclass
class Scan:
    """A project's discovered environment."""

    project: str
    path: str
    base_branch: str
    inventory: scan.Inventory
    branches: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "path": self.path,
            "base_branch": self.base_branch,
            "branches": self.branches,
            "items": [item.to_dict() for item in self.inventory.items],
            "notes": self.inventory.notes,
        }


def scan_project(project: Project) -> Scan:
    """Discover a project's environment in its main checkout (read only)."""
    root = Path(project.path)
    inventory = provider_inventory(root)
    task_files(root, inventory)
    merged = scan.Inventory(notes=inventory.notes)
    seen: set[str] = set()
    for item in inventory.items:  # AGENTS.md is Codex's and OpenCode's: listed once
        key = f"{item.kind}:{item.path}#{item.entry}" if item.kind == scan.RULE else item.id
        if key not in seen:
            seen.add(key)
            merged.add(item)
    mark_tracked(root, project.base_branch, merged)
    branches = git.recent_branches(root, MAX_BRANCHES, GIT_SECONDS)
    return Scan(project.name, project.path, project.base_branch, merged, branches)


# -- canonical forms ----------------------------------------------------------


# In profiles.py, which bindings.py shares them with (it may not import this module).
canonical_markdown = profiles.canonical_markdown
canonical_toml = profiles.canonical_toml
sha = profiles.sha


# -- pins -------------------------------------------------------------------


def _items(project_path: str | Path) -> scan.Inventory:
    return provider_inventory(project_path)


def _pin_file(root: Path, item: scan.Item) -> dict[str, Any] | None:
    """The pin of a definition file: path, sha256 of the canonical form, the content as
    read, and its size and mtime (for the quick check)."""
    text = scan.read_text(root, item.path)
    if text is None:
        return None
    form = canonical_toml(text) if item.path.endswith(".toml") else canonical_markdown(text)
    if form is None:
        return None
    stat = scan.file_stat(root, item.path)
    return {
        "path": item.path,
        "sha256": sha(form),
        "content": text,
        "stat": list(stat) if stat else None,
    }


def _pin_entry(root: Path, path: str, table: str, name: str) -> dict[str, Any] | None:
    """The pin of an entry of a JSON file (an MCP server, an opencode.json agent)."""
    data = scan.read_json(root, path)
    entries = data.get(table) if isinstance(data, dict) else None
    if not isinstance(entries, dict) or name not in entries:
        return None
    stat = scan.file_stat(root, path)
    entry = entries[name]
    return {
        "path": path,
        "table": table,
        "entry": name,
        "sha256": sha(profiles.canonical(entry)),
        "content": entry,
        "stat": list(stat) if stat else None,
    }


def _pin(root: Path, item: scan.Item) -> dict[str, Any] | None:
    if item.entry and item.table:
        return _pin_entry(root, item.path, item.table, item.entry)
    return _pin_file(root, item)


def pins(profile: dict[str, Any], project_path: str | Path) -> dict[str, Any]:
    """The pins of a profile in a main checkout: `entries` (key -> pin) for each MCP server
    it names (`mcp:<file>:<name>`) and each agent definition its roles map
    (`agent:<provider>:<name>`); `missing`: the keys of those not found (an MCP server in no
    file, a definition the provider does not have); `inventory`: the ids of the watched
    items found now."""
    root = Path(project_path)
    inventory = _items(root)
    entries: dict[str, Any] = {}
    missing: list[str] = []
    servers = (profile.get("environment") or {}).get("mcp_servers") or []
    for name in servers:
        found = [i for i in inventory.items if i.kind == scan.MCP_SERVER and i.name == name]
        for item in found:
            pin = _pin(root, item)
            if pin is not None:
                entries[f"mcp:{item.path}:{name}"] = {**pin, "provider": item.provider}
        if not found:
            missing.append(f"mcp:{name}")
    for slot, mapping in (profile.get("roles") or {}).items():
        if not isinstance(mapping, dict):
            continue
        for provider, name in mapping.items():
            if provider == "missing" or not isinstance(name, str):
                continue
            key = f"agent:{provider}:{name}"
            if key in entries:
                entries[key]["slots"] = sorted({*entries[key]["slots"], slot})
                continue
            item = next(
                (
                    i
                    for i in inventory.items
                    if i.kind == scan.AGENT and i.provider == provider and i.name == name
                ),
                None,
            )
            pin = _pin(root, item) if item else None
            if pin is None:
                missing.append(key)
            else:
                entries[key] = {**pin, "provider": provider, "name": name, "slots": [slot]}
    return {
        "version": PINS_VERSION,
        "entries": entries,
        "missing": sorted(set(missing)),
        "inventory": sorted({item.id for item in inventory.items if item.kind in WATCHED}),
    }


def pin_hashes(pinned: dict[str, Any]) -> dict[str, str | None]:
    """key -> sha256 of a pins record (None for a missing one): what an approval shown to
    the owner granted, to compare with the pins at the time of approving."""
    hashes: dict[str, str | None] = {
        key: pin.get("sha256") for key, pin in (pinned.get("entries") or {}).items()
    }
    hashes.update({key: None for key in pinned.get("missing") or []})
    return hashes


# -- drift -------------------------------------------------------------------


@dataclass
class Drift:
    """How a project differs from its approval. `items`: what changed (kind, what, key,
    detail); `complete`: False when the time budget ran out before everything was looked at;
    `quick`: only the file and the pins were looked at."""

    project: str
    state: str
    approved: bool
    items: list[dict[str, Any]] = field(default_factory=list)
    complete: bool = True
    quick: bool = False
    notes: list[str] = field(default_factory=list)

    def add(self, kind: str, what: str, key: str, detail: str = "", mark: str = "") -> None:
        self.items.append({"kind": kind, "what": what, "key": key, "detail": detail, "mark": mark})

    @property
    def marks(self) -> set[str]:
        """One string per drift, stable while it lasts: what tells a new drift."""
        return {f"{i['kind']}:{i['what']}:{i['key']}:{i['mark']}" for i in self.items}

    def to_dict(self) -> dict[str, Any]:
        return {
            "project": self.project,
            "state": self.state,
            "approved": self.approved,
            "drift": [{k: v for k, v in i.items() if k != "mark"} for i in self.items],
            "complete": self.complete,
            "quick": self.quick,
            "notes": self.notes,
        }

    def lines(self) -> list[str]:
        return [
            f"{i['kind']} {i['key']}: {i['what']}" + (f" ({i['detail']})" if i["detail"] else "")
            for i in self.items
        ]


FILE_WHY = {
    profiles.CHANGED: "the file changed since the approval",
    profiles.MISSING_FILE: "the file is gone",
    profiles.INVALID: "the file has errors",
}


def _check_pins(
    root: Path, pinned: dict[str, Any], report: Drift, deadline: float, quick: bool
) -> None:
    entries = pinned.get("entries") or {}
    for key, pin in sorted(entries.items()):
        if time.monotonic() > deadline:
            report.complete = False
            return
        path = pin.get("path") or ""
        stat = scan.file_stat(root, path)
        if stat is None:
            report.add("pin", "vanished", key, path)
            continue
        if quick and pin.get("stat") and list(stat) == pin["stat"]:
            continue  # size and mtime as pinned: unchanged
        if pin.get("table"):
            now = _pin_entry(root, path, pin["table"], pin.get("entry") or "")
        else:
            now = _pin_file(root, scan.Item(scan.AGENT, "", path))
        if now is None:
            report.add("pin", "vanished", key, path)
        elif now["sha256"] != pin.get("sha256"):
            report.add("pin", "changed", key, path, now["sha256"])
    if quick:
        return
    inventory = _items(root)
    for key in pinned.get("missing") or []:
        kind, _, rest = key.partition(":")
        if kind == "mcp":
            hit = any(i.kind == scan.MCP_SERVER and i.name == rest for i in inventory.items)
        else:
            provider, _, name = rest.partition(":")
            hit = any(
                i.kind == scan.AGENT and i.provider == provider and i.name == name
                for i in inventory.items
            )
        if hit:
            report.add("pin", "appeared", key, "not found when approved; not pinned")
    if "inventory" in pinned:
        known = set(pinned["inventory"])
        for item in inventory.items:
            if item.kind in WATCHED and item.id not in known:
                report.add("new", item.kind, item.name, item.path)


def _check_sources(project: Project, profile: dict[str, Any], report: Drift) -> None:
    root = Path(project.path)
    for source in profile.get("sources") or []:
        path = source.get("path") if isinstance(source, dict) else None
        if not isinstance(path, str) or not scan.relative(path):
            continue
        name = str(source.get("name"))
        if source.get("ref", "base") == "checkout":
            text = scan.read_text(root, path)
            where = path
        else:
            text = git.show_file(root, project.base_branch, path, SOURCE_FILE_BYTES, GIT_SECONDS)
            where = f"{project.base_branch}:{path}"
        if text is None:
            report.add("source", "gone", name, where)
            continue
        columns = source.get("columns")
        if source.get("kind") != "markdown-table" or not isinstance(columns, dict):
            continue
        heading = (source.get("select") or {}).get("heading")
        found = tables(text)
        table = next((t for t in found if heading is None or t["heading"] == heading), None)
        if table is None:
            report.add("source", "table gone", name, f"no table under {heading!r} in {where}")
            continue
        wanted = [
            column
            for value in columns.values()
            for column in (value if isinstance(value, list) else [value])
            if isinstance(column, str)
        ]
        gone = [column for column in wanted if column not in table["columns"]]
        if gone:
            report.add("source", "columns gone", name, ", ".join(gone), ",".join(gone))


def drift(
    store: Store,
    project: Project,
    quick: bool = False,
    budget: float | None = None,
) -> Drift:
    """How the project differs from its approval (nothing when none counts). `quick`: the
    file and the pins only, a pinned file of unchanged size and mtime not read again;
    `budget`: seconds after which the rest is skipped (`complete` False)."""
    deadline = time.monotonic() + (budget if budget is not None else 3600.0)
    status = profiles.status(store, project.name, project.path)
    approval = status.approval
    report = Drift(project.name, status.state, approval is not None, quick=quick)
    if approval is None:
        return report
    if status.drift:
        report.add("file", status.drift, ".orch/project.toml", FILE_WHY[status.drift],
                   status.file.sha256 or "")  # fmt: skip
    _check_pins(Path(project.path), approval.pinned, report, deadline, quick)
    if not quick and report.complete and status.profile:
        _check_sources(project, status.profile, report)
    return report


def settle(store: Store, project: Project) -> None:
    """Take the drift found now as known to the approval that counts: called when it is
    approved, so that what the owner approved with (a file a worker is yet to commit)
    raises no decision."""
    approval = profiles.latest(store, project.name)
    if approval is not None:
        found = drift(store, project, quick=True, budget=LEAD_CHECK_SECONDS)
        profiles.set_seen(store, approval.id, sorted(found.marks))


def lead_turn_check(
    store: Store, agent: Agent, project: Project, budget: float = LEAD_CHECK_SECONDS
) -> str | None:
    """The check at the start of a lead's turn: the quick drift check within `budget`
    seconds. A drift not seen before raises one decision for the lead; the line to log for
    the turn, None when there is nothing new."""
    approval = profiles.latest(store, project.name)
    if approval is None:
        return None
    found = drift(store, project, quick=True, budget=budget)
    marks, seen = found.marks, approval.seen
    new = marks - seen
    profiles.set_seen(store, approval.id, sorted(marks if found.complete else marks | seen))
    if not new:
        return None
    fresh = [line for item, line in zip(found.items, found.lines(), strict=True)
             if f"{item['kind']}:{item['what']}:{item['key']}:{item['mark']}" in new]  # fmt: skip
    listed = "; ".join(fresh)
    question = (
        f"The profile of '{project.name}' drifted from its approval: {listed}. The approved"
        " copy applies until it is approved again."
    )
    if len(question) > decisions.QUESTION_CHARS:
        question = question[: decisions.QUESTION_CHARS - 1] + "…"
    cli = config.CLI_NAME
    recommendation = (
        f"Check `{cli} project profile drift {project.name}`; approve the current state with"
        f" `{cli} project profile approve {project.name}`, or have the change undone."
    )
    decision = decisions.record(store, agent, question, None, recommendation)
    return f"profile drift: {listed} (decision #{decision.id})"
