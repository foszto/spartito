"""Reading a repository's own agent files for discovery (`Provider.discover`), bounded and
contained: what each provider's `discover` and the pins of an approved profile share.

Nothing here runs anything from the repository. Every read is bounded (MAX_FILE_BYTES per
file, MAX_LISTED entries per listing, MAX_WALK_DEPTH levels of directories, MAX_ITEMS items
per inventory) and contained: a path is relative, without `..`, and is read or listed only
when it resolves, every link along it followed (a linked `.claude` as much as a linked
file), to a place inside the repository, checked again on the open descriptor (a parent
directory swapped for a link meanwhile is not read); a walk never enters a linked directory. Parsing is
linear in the input (no backtracking regular expressions), and a frontmatter line longer
than MAX_LINE_CHARS or nested deeper than MAX_NESTING makes it unreadable. What is skipped
is said in the inventory's notes, never raised.

An inventory holds names, paths, frontmatter or TOML keys and table headers, not contents
(docs/project-environments-design.md, §4).

It lives with the providers (infra), not in a domain module, because the providers call it
and may not import upward (tests/test_architecture.py).
"""

from __future__ import annotations

import fcntl
import json
import os
import stat
import tomllib
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any

MAX_FILE_BYTES = 256 * 1024
MAX_LISTED = 200  # entries of one directory listing that are looked at
MAX_WALK_DEPTH = 4  # levels below a listed directory (commands/**)
MAX_ITEMS = 1000  # items of one inventory
MAX_JSON_DEPTH = 32
MAX_LINE_CHARS = 2000  # a frontmatter line, a table line (discovery.py)
MAX_NESTING = 4  # nested mappings in a frontmatter

# The kinds of an inventory's items.
RULE, SKILL, COMMAND, AGENT, MCP_SERVER, HOOKS, TASK_FILE = (
    "rule",
    "skill",
    "command",
    "agent",
    "mcp_server",
    "hooks",
    "task_file",
)


@dataclass
class Item:
    """One thing a repository defines. `path` is relative (POSIX) to the main checkout;
    `entry`: the entry's name inside the file when the file holds several (an MCP server in
    `.mcp.json`, an agent in `opencode.json`) and `table` the file's table that holds it
    (`mcpServers`, `agent`); `keys`: its frontmatter or TOML keys;
    `headers`: a task file's table headers; `tracked`: whether it is committed on the base
    branch (None: not known), i.e. present in worktrees."""

    kind: str
    name: str
    path: str
    provider: str | None = None
    entry: str | None = None
    table: str | None = None
    keys: list[str] = field(default_factory=list)
    headers: list[dict[str, Any]] = field(default_factory=list)
    tracked: bool | None = None

    @property
    def id(self) -> str:
        """Stable across scans: kind, provider, path and entry."""
        return f"{self.kind}:{self.provider or ''}:{self.path}" + (
            f"#{self.entry}" if self.entry else ""
        )

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        return {key: value for key, value in data.items() if value not in (None, [])} | {
            "tracked": self.tracked
        }


@dataclass
class Inventory:
    """What one scan found, and what it skipped or cut (`notes`)."""

    items: list[Item] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def add(self, item: Item) -> None:
        if len(self.items) >= MAX_ITEMS:
            if not any(note.startswith("more than") for note in self.notes):
                self.notes.append(f"more than {MAX_ITEMS} items: the rest is not listed")
            return
        self.items.append(item)

    def note(self, text: str) -> None:
        if text not in self.notes and len(self.notes) < MAX_LISTED:
            self.notes.append(text)

    def extend(self, other: Inventory) -> None:
        for item in other.items:
            self.add(item)
        for note in other.notes:
            self.note(note)


def relative(path: str) -> bool:
    """A path inside the repository: relative, without `..`."""
    pure = PurePosixPath(path.replace("\\", "/"))
    return bool(path) and not pure.is_absolute() and ".." not in pure.parts


def contained(root: Path, rel: str) -> Path | None:
    """Where `rel` really is, every link along the whole path followed (a linked `.claude`
    as much as a linked file), when that stays inside the repository; None when it leaves
    it, or cannot be resolved."""
    if not relative(rel):
        return None
    try:
        base = root.resolve()
        path = (root / rel).resolve()
        path.relative_to(base)
    except ValueError, OSError, RuntimeError:
        return None
    return path


def through_links(root: Path, rel: str) -> tuple[str, list[str]] | None:
    """Where `rel` really is in the repository, and the links along it, as paths relative to
    the repository: (the target, the links passed through). A worktree has the target only
    when it and every one of those links are committed (git keeps a link as a link and does
    not follow it). None when the path leaves the repository or cannot be resolved."""
    if not relative(rel):
        return None
    try:
        base = root.resolve()
    except OSError, RuntimeError:
        return None
    real = PurePosixPath()
    links: list[str] = []
    for part in PurePosixPath(rel.replace("\\", "/")).parts:
        candidate = real / part
        if part == ".":
            continue
        try:
            linked = (base / candidate).is_symlink()
            if linked:
                links.append(candidate.as_posix())
                target = (base / candidate).resolve().relative_to(base)
                candidate = PurePosixPath(target.as_posix())
        except ValueError, OSError, RuntimeError:
            return None
        real = candidate
    return real.as_posix(), links


def _inside(root: Path, fd: int) -> bool | None:
    """Whether the file or directory open at `fd` is inside the repository, by the path the
    system gives for the descriptor itself (macOS F_GETPATH, Linux /proc/self/fd); None
    where the system cannot say."""
    found: str | None = None
    try:
        get_path = getattr(fcntl, "F_GETPATH", None)
        if get_path is not None:
            found = fcntl.fcntl(fd, get_path, bytes(1024)).split(b"\0", 1)[0].decode()
        elif os.path.isdir("/proc/self/fd"):
            found = os.readlink(f"/proc/self/fd/{fd}")
    except OSError, UnicodeDecodeError:
        return False
    if not found:
        return None
    try:
        Path(found).relative_to(root.resolve())
    except ValueError, OSError, RuntimeError:
        return False
    return True


def _still_inside(root: Path, rel: str, fd: int) -> bool:
    """Whether what was opened at `fd` for `rel` is inside the repository. Resolving and
    opening are two steps, and O_NOFOLLOW guards only the last component: a parent directory
    swapped for a link between them would be opened through. So the open descriptor itself
    is checked: by its path where the system gives one, else by resolving `rel` again and
    comparing that file's identity with the descriptor's."""
    inside = _inside(root, fd)
    if inside is not None:
        return inside
    again = contained(root, rel)
    if again is None:
        return False
    try:
        now, opened = again.stat(), os.fstat(fd)
    except OSError:
        return False
    return (now.st_dev, now.st_ino) == (opened.st_dev, opened.st_ino)


def still_inside(root: Path, rel: str, fd: int) -> bool:
    """`_still_inside` for other readers of a repository (sources/markdown.py)."""
    return _still_inside(root, rel, fd)


def _refused(root: Path, rel: str, inventory: Inventory | None) -> Path | None:
    """The resolved path of `rel`, or None with a note why it is refused (a path that is
    not relative, one that leads out of the repository through a link)."""
    path = contained(root, rel)
    if path is None and inventory is not None:
        if not relative(rel):
            inventory.note(f"{rel}: not a path inside the repository")
        elif os.path.lexists(root / rel):
            inventory.note(f"{rel}: leads out of the repository through a link, skipped")
    return path


def _regular(root: Path, rel: str, inventory: Inventory | None) -> Path | None:
    """The resolved file at `rel`, when it is a regular file inside the repository
    (directly or through links that stay inside); else None."""
    path = _refused(root, rel, inventory)
    if path is None:
        return None
    try:
        return path if stat.S_ISREG(path.stat().st_mode) else None
    except OSError:
        return None


def read_text(root: Path, rel: str, inventory: Inventory | None = None) -> str | None:
    """A file's text (UTF-8; a byte order mark is dropped), or None when it is missing,
    not a contained regular file, larger than MAX_FILE_BYTES or not UTF-8 (with a note)."""
    path = _regular(root, rel, inventory)
    if path is None:
        return None
    # The resolved path has no links left; one put there since is not followed.
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        expected = path.stat()
        fd = os.open(path, flags)
    except OSError:
        return None
    try:
        opened = os.fstat(fd)
        same = (opened.st_dev, opened.st_ino) == (expected.st_dev, expected.st_ino)
        if not stat.S_ISREG(opened.st_mode) or not same:  # swapped since the check
            return None
        if not _still_inside(root, rel, fd):  # a parent directory swapped for a link
            if inventory is not None:
                inventory.note(f"{rel}: changed while read, skipped")
            return None
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            raw = handle.read(MAX_FILE_BYTES + 1)
    except OSError:
        return None
    finally:
        if fd >= 0:
            os.close(fd)
    if len(raw) > MAX_FILE_BYTES:
        if inventory is not None:
            inventory.note(f"{rel}: larger than {MAX_FILE_BYTES} bytes, skipped")
        return None
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        if inventory is not None:
            inventory.note(f"{rel}: not UTF-8, skipped")
        return None


def file_stat(root: Path, rel: str) -> tuple[int, int] | None:
    """(size, mtime_ns) of a contained regular file, None otherwise: what tells a cheap
    check that a file has not changed."""
    path = _regular(root, rel, None)
    if path is None:
        return None
    try:
        info = path.stat()
    except OSError:
        return None
    return info.st_size, info.st_mtime_ns


def _depth(data: Any) -> int:
    deepest, todo = 0, [(data, 0)]
    while todo:
        value, depth = todo.pop()
        if isinstance(value, dict | list):
            depth += 1
            deepest = max(deepest, depth)
            if depth <= MAX_JSON_DEPTH:
                inner = value.values() if isinstance(value, dict) else value
                todo.extend((item, depth) for item in inner)
    return deepest


def parse_json(text: str) -> Any:
    """Parsed JSON, or None for invalid or too deeply nested data."""
    try:
        data = json.loads(text)
    except ValueError, RecursionError:
        return None
    return data if _depth(data) <= MAX_JSON_DEPTH else None


def read_json(root: Path, rel: str, inventory: Inventory | None = None) -> Any:
    text = read_text(root, rel, inventory)
    if text is None:
        return None
    data = parse_json(text)
    if data is None and inventory is not None:
        inventory.note(f"{rel}: not valid JSON, skipped")
    return data


def parse_toml(text: str) -> dict[str, Any] | None:
    try:
        data = tomllib.loads(text)
    except Exception:  # TOMLDecodeError, RecursionError on deep nesting
        return None
    return data if _depth(data) <= MAX_JSON_DEPTH else None


def read_toml(root: Path, rel: str, inventory: Inventory | None = None) -> dict[str, Any] | None:
    text = read_text(root, rel, inventory)
    if text is None:
        return None
    data = parse_toml(text)
    if data is None and inventory is not None:
        inventory.note(f"{rel}: not valid TOML, skipped")
    return data


def listing(
    root: Path,
    rel: str,
    inventory: Inventory,
    suffix: str | None = None,
    dirs: bool = False,
    depth: int = 0,
    nested: bool = False,
) -> list[str]:
    """The entries of a directory of the repository, relative paths, sorted: its files
    (with `suffix` only those) or, with `dirs`, its directories; with `depth`, files also
    that many levels below (directories are walked, never through a link). At most
    MAX_LISTED entries per directory are looked at (a note says when there were more)."""
    base = _refused(root, rel, inventory)
    try:
        if base is None or not base.is_dir():
            return []
    except OSError:
        return []
    found: list[str] = []
    # Listed through a descriptor checked to be inside: the directory resolved above may have
    # been swapped for a link (or a parent of it) since.
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        dir_fd = os.open(base, flags)
    except OSError:
        return []
    try:
        if not _still_inside(root, rel, dir_fd):
            inventory.note(f"{rel}: changed while listed, skipped")
            return []
        entries = sorted(os.scandir(dir_fd), key=lambda entry: entry.name)
        if len(entries) > MAX_LISTED:
            inventory.note(f"{rel}: more than {MAX_LISTED} entries, the rest not read")
            entries = entries[:MAX_LISTED]
        # Typed while the descriptor is open: without the type from the directory listing
        # (DT_UNKNOWN), is_dir and is_symlink stat the entry through it.
        typed: list[tuple[str, bool, bool]] = []
        for entry in entries:
            try:
                is_dir = entry.is_dir(follow_symlinks=False)
                is_link = not is_dir and entry.is_symlink()
            except OSError:
                continue
            typed.append((entry.name, is_dir, is_link))
    except OSError:
        return []
    finally:
        os.close(dir_fd)
    for name, is_dir, is_link in typed:
        inner = f"{rel}/{name}"
        if dirs:
            if is_dir:
                found.append(inner)
            elif is_link:
                inventory.note(f"{inner}: a linked directory, not read")
            continue
        if is_dir:
            if depth > 0:
                found += listing(root, inner, inventory, suffix, depth=depth - 1, nested=True)
            elif nested:
                inventory.note(f"{inner}: too deep, not read")
            continue
        if suffix is None or name.endswith(suffix):
            found.append(inner)
    return found


# -- frontmatter: the subset of YAML that agent definitions use ------------------


def _comment_or_nothing(rest: str) -> bool:
    rest = rest.lstrip()
    return not rest or rest.startswith("#")


def _uncommented(value: str) -> str:
    """`value` without a trailing ` # comment` (a `#` after whitespace), in one pass."""
    for n, char in enumerate(value):
        if char == "#" and n and value[n - 1] in " \t":
            return value[:n].rstrip()
    return value


def _flow_items(inner: str) -> list[str]:
    """The items of a flow list's inside, split on the commas outside quotes, in one pass."""
    parts, start, quote = [], 0, ""
    for n, char in enumerate(inner):
        if quote:
            if char == quote:
                quote = ""
        elif char in "\"'":
            quote = char
        elif char == ",":
            parts.append(inner[start:n])
            start = n + 1
    parts.append(inner[start:])
    return parts


def _single_quoted(value: str) -> tuple[str, int] | None:
    """A single-quoted scalar at the start of `value` ('' is a quote): its text and where
    it ends; None when it is not closed."""
    out, n = [], 1
    while n < len(value):
        char = value[n]
        if char == "'":
            if value[n + 1 : n + 2] == "'":
                out.append("'")
                n += 2
                continue
            return "".join(out), n + 1
        out.append(char)
        n += 1
    return None


def _integer(value: str) -> bool:
    digits = value[1:] if value.startswith("-") else value
    return bool(digits) and digits.isascii() and digits.isdigit()


def _scalar(text: str) -> Any:
    value = text.strip()
    if not value:
        return None
    if value[0] == '"':
        try:
            parsed, end = json.JSONDecoder().raw_decode(value)
        except ValueError:
            parsed, end = None, 0
        if end and _comment_or_nothing(value[end:]):
            return parsed
    if value[0] == "'":
        quoted = _single_quoted(value)
        if quoted and _comment_or_nothing(value[quoted[1] :]):
            return quoted[0]
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [_scalar(part) for part in _flow_items(inner)] if inner else []
    value = _uncommented(value)
    lowered = value.lower()
    if lowered in ("true", "false"):
        return lowered == "true"
    if lowered in ("null", "~"):
        return None
    if _integer(value):
        return int(value)
    return value


def _block(lines: list[str], start: int) -> tuple[list[str], int]:
    """The indented lines from `start` on (dedented), and where they end."""
    taken: list[str] = []
    end = start
    while end < len(lines) and (not lines[end].strip() or lines[end][:1] in (" ", "\t")):
        taken.append(lines[end])
        end += 1
    while taken and not taken[-1].strip():
        taken.pop()
    indent = min((len(line) - len(line.lstrip()) for line in taken if line.strip()), default=0)
    return [line[indent:] for line in taken], end


def _mapping(lines: list[str], depth: int = 1) -> dict[str, Any]:
    if depth > MAX_NESTING:
        raise ValueError("nested too deeply")
    data: dict[str, Any] = {}
    n = 0
    while n < len(lines):
        line = lines[n]
        n += 1
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        if line[:1] in (" ", "\t") or ":" not in line:
            raise ValueError(f"cannot read line {line!r}")
        key, _, rest = line.partition(":")
        key, rest = key.strip().strip("\"'"), rest.strip()
        if rest[:1] in ("|", ">"):
            block, n = _block(lines, n)
            data[key] = ("\n" if rest[0] == "|" else " ").join(block) + (
                "\n" if block and "-" not in rest else ""
            )
        elif rest and not rest.startswith("#"):
            data[key] = _scalar(rest)
        else:
            block, n = _block(lines, n)
            if block and all(b.startswith("- ") or b == "-" for b in block if b.strip()):
                data[key] = [_scalar(b[1:]) for b in block if b.strip()]
            elif block:
                data[key] = _mapping(block, depth + 1)
            else:
                data[key] = None
    return data


def frontmatter(text: str) -> tuple[dict[str, Any] | None, str, str | None]:
    """(the frontmatter parsed, the body, the frontmatter's raw text) of a Markdown file. No
    frontmatter: (None, the text, None). A frontmatter this subset of YAML cannot read
    (anchors, nested lists, multi-document) gives ({"$raw": raw}, body, raw): the raw text
    kept, so that it can still be hashed."""
    text = text.replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return None, text, None
    lines = text.split("\n")
    for n in range(1, len(lines)):
        if lines[n].rstrip() in ("---", "..."):
            raw = "\n".join(lines[1:n])
            body = "\n".join(lines[n + 1 :])
            if any(len(line) > MAX_LINE_CHARS for line in lines[1:n]):
                return {"$raw": raw}, body, raw
            try:
                return _mapping(lines[1:n]), body, raw
            except ValueError, RecursionError:
                return {"$raw": raw}, body, raw
    return None, text, None


# -- what the providers' discover() share ------------------------------------------


def _keys(meta: dict[str, Any] | None) -> list[str]:
    return sorted(key for key in meta or {} if key != "$raw")


def markdown(
    root: Path,
    rel: str,
    kind: str,
    provider: str,
    inventory: Inventory,
    name: str | None = None,
    named_by_frontmatter: bool = False,
) -> None:
    """An item for one Markdown file: its frontmatter's keys; named `name`, else by its
    frontmatter's `name` (with `named_by_frontmatter`), else by the file's stem."""
    text = read_text(root, rel, inventory)
    if text is None:
        return
    meta, _, _ = frontmatter(text)
    label = name or PurePosixPath(rel).stem
    if named_by_frontmatter and isinstance((meta or {}).get("name"), str) and meta:
        label = meta["name"].strip() or label
    inventory.add(Item(kind, label, rel, provider, keys=_keys(meta)))


def markdown_dir(
    root: Path,
    rel: str,
    kind: str,
    provider: str,
    inventory: Inventory,
    depth: int = 0,
    named_by_frontmatter: bool = False,
    command_names: bool = False,
) -> None:
    """An item per `*.md` file of a directory (and `depth` levels below). `command_names`:
    named as a slash command, `/dir:name` for `dir/name.md`."""
    for path in listing(root, rel, inventory, ".md", depth=depth):
        name = None
        if command_names:
            inner = PurePosixPath(path).relative_to(rel).with_suffix("")
            name = "/" + ":".join(inner.parts)
        markdown(root, path, kind, provider, inventory, name, named_by_frontmatter)


def skills(root: Path, rel: str, provider: str, inventory: Inventory) -> None:
    """An item per skill: `<rel>/<name>/SKILL.md`."""
    for folder in listing(root, rel, inventory, dirs=True):
        path = f"{folder}/SKILL.md"
        if _regular(root, path, inventory) is not None:
            markdown(root, path, SKILL, provider, inventory, PurePosixPath(folder).name)


def rule(root: Path, rel: str, provider: str, inventory: Inventory) -> None:
    if _regular(root, rel, inventory) is not None:
        inventory.add(Item(RULE, rel, rel, provider))


def entries(root: Path, rel: str, key: str, kind: str, provider: str, inventory: Inventory) -> None:
    """An item per entry of the table `key` in a JSON file (`mcpServers` of `.mcp.json`,
    `agent` of `opencode.json`), with the entry's keys."""
    data = read_json(root, rel, inventory)
    table = data.get(key) if isinstance(data, dict) else None
    if not isinstance(table, dict):
        return
    for name, entry in list(table.items())[:MAX_LISTED]:
        keys = sorted(entry) if isinstance(entry, dict) else []
        inventory.add(Item(kind, name, rel, provider, entry=name, table=key, keys=keys))
