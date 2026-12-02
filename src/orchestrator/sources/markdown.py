"""The `markdown-table` source: the rows of a Markdown table in a file of the repository;
and the `markdown-list` source (at the end): its list items, read with a user's pattern.

Profile keys: `path` (relative, without `..`), `ref` (`base`, the default: the file as
committed on the project's base branch, `git cat-file`; `checkout`: the main checkout's
working tree), `columns` (`id`, `title`, `status`, optional `description`, one header or a
list, and `url`) and `select.heading` (the first table under that heading; without it, the
first table of the file).

Limits: a file of at most MAX_FILE_BYTES, lines of at most MAX_LINE_CHARS (a longer line
inside the table fails the fetch, as a partial table would read as tasks removed). With
`ref = "checkout"` a path that resolves through a link out of the repository is refused;
with `ref = "base"`, a link blob. The file is parsed in one pass without regular
expressions. Nothing is ever written.

`markdown-list` reads the file the same way (read_text); its `pattern` is at most
MAX_PATTERN_CHARS and runs once per list item, on lines cut to MAX_LINE_CHARS.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

from .. import git
from ..providers import scan
from .base import MAX_TASKS, ExternalTask, SourceContext, SourceError

MAX_FILE_BYTES = 1024 * 1024
MAX_LINE_CHARS = 2000
GIT_SECONDS = 10.0  # one git call at most; the context's deadline is the other bound
REFS = ("base", "checkout")


def heading(line: str) -> str | None:
    """The text of an ATX heading (`## Tasks`, `## Tasks ##`), None for any other line."""
    level = len(line) - len(line.lstrip("#"))
    rest = line[level:]
    if not 1 <= level <= 6 or not rest[:1].isspace():
        return None
    text = rest.strip()
    closed = text.rstrip("#")
    if closed != text and (not closed or closed[-1].isspace()):  # a closing `##` sequence
        text = closed.rstrip()
    return text


def row(line: str) -> list[str] | None:
    """The cells of a table row written `| a | b |`, None for any other line."""
    text = line.strip()
    if len(text) < 2 or text[0] != "|" or text[-1] != "|":
        return None
    return [cell.strip() for cell in text[1:-1].split("|")]


def cells(line: str) -> list[str] | None:
    """As `row`, with `\\|` as a pipe inside a cell (one pass over the line)."""
    text = line.strip()
    if len(text) < 2 or text[0] != "|" or text[-1] != "|" or text.endswith("\\|"):
        return None
    out: list[str] = []
    current: list[str] = []
    escaped = False
    for char in text[1:-1]:
        if escaped:
            current.append(char if char == "|" else "\\" + char)
            escaped = False
        elif char == "\\":
            escaped = True
        elif char == "|":
            out.append("".join(current).strip())
            current = []
        else:
            current.append(char)
    if escaped:
        current.append("\\")
    out.append("".join(current).strip())
    return out


def rule_row(line: str) -> bool:
    """Whether a line is a table's delimiter row: `|---|:--:|`, outer pipes optional."""
    text = line.strip()
    if "|" not in text:
        return False
    text = text.removeprefix("|").removesuffix("|")
    for cell in text.split("|"):
        dashes = cell.strip().removeprefix(":").removesuffix(":")
        if len(dashes) < 2 or dashes.strip("-"):
            return False
    return True


def link_url(cell: str) -> str | None:
    """An http(s) URL from a cell: `[text](url)`, `<url>` or the bare URL; None for anything
    else (no `javascript:` or relative links)."""
    text = cell.strip()
    if text.startswith("[") and text.endswith(")") and "](" in text:
        text = text[text.rindex("](") + 2 : -1].strip()
    elif text.startswith("<") and text.endswith(">"):
        text = text[1:-1].strip()
    if " " in text or not text.lower().startswith(("https://", "http://")):
        return None
    return text


def _names(value: Any) -> list[str]:
    if isinstance(value, str):
        return [value]
    return [v for v in value if isinstance(v, str)] if isinstance(value, list) else []


def parse(text: str, columns: dict[str, Any], under: str | None) -> list[ExternalTask]:
    """The tasks of the first table under the heading `under` (None: of the file). Raises
    SourceError when there is no such table, a named column is missing, or a line of the
    table is too long."""
    lines = text.splitlines()
    current = None
    start = None
    for n, line in enumerate(lines[:-1]):
        if len(line) > MAX_LINE_CHARS:
            continue  # not a heading or a header row we can read
        title = heading(line)
        if title is not None:
            current = title
            continue
        if (under is None or current == under) and cells(line) is not None:
            following = lines[n + 1]
            if len(following) <= MAX_LINE_CHARS and rule_row(following):
                start = n
                break
    if start is None:
        where = f"under the heading {under!r}" if under is not None else "in the file"
        raise SourceError(f"no table {where}")
    header = cells(lines[start]) or []
    index: dict[str, list[int]] = {}
    for key in ("id", "title", "status", "description", "url"):
        names = _names(columns.get(key))
        found = []
        for name in names:
            if name not in header:
                raise SourceError(f"the table has no column {name!r}")
            found.append(header.index(name))
        index[key] = found
    for key in ("id", "title", "status"):
        if not index[key]:
            raise SourceError(f"columns.{key} is missing")
    tasks: list[ExternalTask] = []
    for n in range(start + 2, len(lines)):
        line = lines[n]
        if len(line) > MAX_LINE_CHARS:
            raise SourceError(f"line {n + 1} is longer than {MAX_LINE_CHARS} characters")
        values = cells(line)
        if values is None:
            break

        def cell(at: int, values: list[str] = values) -> str:
            return values[at] if at < len(values) else ""

        external_id = cell(index["id"][0])
        if not external_id:
            continue
        if len(tasks) >= MAX_TASKS:
            raise SourceError(f"more than {MAX_TASKS} rows")
        description = "\n".join(v for v in (cell(at) for at in index["description"]) if v)
        url = link_url(cell(index["url"][0])) if index["url"] else None
        tasks.append(
            ExternalTask(
                external_id,
                cell(index["title"][0]),
                cell(index["status"][0]),
                description,
                url,
            )
        )
    return tasks


def read_checkout(root: Path, rel: str) -> bytes:
    """The file's bytes in the working tree, refused when the path leaves the repository
    (every link along it followed) or is not a regular file. Raises SourceError."""
    if not scan.relative(rel):
        raise SourceError(f"{rel!r} must be a relative path inside the repository, without ..")
    path = scan.contained(root, rel)
    if path is None:
        raise SourceError(f"{rel} resolves to a place outside the repository")
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        expected = path.stat()
        fd = os.open(path, flags)
    except FileNotFoundError:
        raise SourceError(f"{rel} does not exist") from None
    except OSError as exc:
        raise SourceError(f"{rel} cannot be read: {exc.strerror}") from None
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode):
            raise SourceError(f"{rel} is not a regular file")
        if (opened.st_dev, opened.st_ino) != (expected.st_dev, expected.st_ino):
            raise SourceError(f"{rel} changed while it was read")
        # O_NOFOLLOW guards only the last component: a directory above it swapped for a
        # link after it was resolved is opened through, so the descriptor itself is checked.
        if not scan.still_inside(root, rel, fd):
            raise SourceError(f"{rel} resolves to a place outside the repository")
        if opened.st_size > MAX_FILE_BYTES:
            raise SourceError(f"{rel} is larger than {MAX_FILE_BYTES} bytes")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            return handle.read(MAX_FILE_BYTES + 1)
    except OSError as exc:
        raise SourceError(f"{rel} cannot be read: {exc.strerror}") from None
    finally:
        if fd >= 0:
            os.close(fd)


def read_base(root: Path, base: str, rel: str, ctx: SourceContext) -> bytes:
    if not scan.relative(rel):
        raise SourceError(f"{rel!r} must be a relative path inside the repository, without ..")
    try:
        return git.read_blob(root, base, rel, MAX_FILE_BYTES, min(GIT_SECONDS, ctx.left()))
    except git.GitError as exc:
        raise SourceError(str(exc)) from None


def decode(raw: bytes, where: str) -> str:
    if len(raw) > MAX_FILE_BYTES:
        raise SourceError(f"{where} is larger than {MAX_FILE_BYTES} bytes")
    try:
        return raw.decode("utf-8").removeprefix("﻿")
    except UnicodeDecodeError:
        raise SourceError(f"{where} is not UTF-8") from None


def read_text(ctx: SourceContext) -> str:
    """The text of the source's `path`, read by its `ref` (`base`, the default, or
    `checkout`) with the path rules and caps above. Raises SourceError."""
    rel = ctx.config.get("path")
    if not isinstance(rel, str):
        raise SourceError("the source needs `path`")
    ref = ctx.config.get("ref", "base")
    if ref == "checkout":
        raw, where = read_checkout(ctx.checkout, rel), rel
    elif ref == "base":
        raw, where = read_base(ctx.checkout, ctx.base_branch, rel, ctx), f"{ctx.base_branch}:{rel}"
    else:
        raise SourceError(f"ref must be one of: {', '.join(REFS)}")
    ctx.left()
    return decode(raw, where)


def under_heading(config: dict[str, Any]) -> str | None:
    """The source's `select.heading`, None without one."""
    select = config.get("select") if isinstance(config.get("select"), dict) else {}
    return select.get("heading") if isinstance(select.get("heading"), str) else None


def heading_errors(config: dict[str, Any]) -> list[str]:
    heading_ = (config.get("select") or {}).get("heading")
    if heading_ is not None and not isinstance(heading_, str):
        return ["select.heading must be a string"]
    return []


class MarkdownTable:
    kind = "markdown-table"
    needs_credential = False
    keys = ("path", "ref", "columns")

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = [
            f"a markdown-table source needs `{name}`"
            for name in ("columns", "path")
            if name not in config
        ]
        return errors + heading_errors(config)

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        columns = ctx.config.get("columns")
        if not isinstance(ctx.config.get("path"), str) or not isinstance(columns, dict):
            raise SourceError("the source needs `path` and `columns`")
        text = read_text(ctx)
        return parse(text, columns, under_heading(ctx.config))


# -- markdown-list ---------------------------------------------------------------------

MAX_PATTERN_CHARS = 200
PATTERN_GROUPS = ("id", "title", "status")  # required; `url` is optional
ORDERED_MARKS = (".", ")")


def list_item(line: str) -> str | None:
    """The text of a list item (`- x`, `* x`, `+ x`, `1. x`, `1) x`, indented or not) after
    its marker, None for any other line."""
    text = line.lstrip()
    if text[:1] in ("-", "*", "+") and text[1:2] in (" ", "\t"):
        return text[2:].lstrip()
    digits = len(text) - len(text.lstrip("0123456789"))
    marked = 1 <= digits <= 9 and text[digits : digits + 1] in ORDERED_MARKS
    if marked and text[digits + 1 : digits + 2] in (" ", "\t"):
        return text[digits + 2 :].lstrip()
    return None


def compiled(pattern: Any) -> tuple[re.Pattern[str] | None, list[str]]:
    """The source's `pattern` compiled, or None and why not: a string of at most
    MAX_PATTERN_CHARS that compiles and has the named groups id, title and status."""
    if not isinstance(pattern, str):
        return None, ["pattern must be a string"]
    if len(pattern) > MAX_PATTERN_CHARS:
        return None, [f"pattern is longer than {MAX_PATTERN_CHARS} characters"]
    try:
        found = re.compile(pattern)
    except (re.error, RecursionError, OverflowError) as exc:
        return None, [f"pattern does not compile: {exc}"]
    missing = [name for name in PATTERN_GROUPS if name not in found.groupindex]
    if missing:
        named = ", ".join(f"(?P<{name}>…)" for name in missing)
        return None, [f"pattern needs the named group{'s' if len(missing) > 1 else ''} {named}"]
    return found, []


def parse_list(text: str, pattern: re.Pattern[str], under: str | None) -> list[ExternalTask]:
    """The tasks of the list items the pattern matches (`re.match` on the item's text after
    its marker, each line cut to MAX_LINE_CHARS), under the heading `under` (until the next
    heading; None: the whole file). Items it does not match, or with an empty id, are
    skipped. Raises SourceError when there is no such heading or too many tasks."""
    current = None
    seen = under is None
    tasks: list[ExternalTask] = []
    has_url = "url" in pattern.groupindex
    for line in text.splitlines():
        line = line[:MAX_LINE_CHARS]
        title = heading(line)
        if title is not None:
            current = title
            seen = seen or title == under
            continue
        if under is not None and current != under:
            continue
        item = list_item(line)
        found = pattern.match(item) if item is not None else None
        if found is None or not (external_id := (found.group("id") or "").strip()):
            continue
        if len(tasks) >= MAX_TASKS:
            raise SourceError(f"more than {MAX_TASKS} list items")
        url = link_url(found.group("url") or "") if has_url else None
        tasks.append(
            ExternalTask(
                external_id,
                (found.group("title") or "").strip(),
                (found.group("status") or "").strip(),
                url=url,
            )
        )
    if not seen:
        raise SourceError(f"no heading {under!r}")
    return tasks


class MarkdownList:
    """The `markdown-list` source: list items of a file read with a `pattern` (Python `re`,
    named groups id, title, status and optional url), the same path rules, caps and `ref`
    as markdown-table. A catastrophic pattern is bounded by the sync child's deadline: the
    process is killed."""

    kind = "markdown-list"
    needs_credential = False
    keys = ("path", "ref", "pattern")

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = [
            f"a markdown-list source needs `{name}`"
            for name in ("pattern", "path")
            if name not in config
        ]
        if "pattern" in config:
            errors += compiled(config["pattern"])[1]
        return errors + heading_errors(config)

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        pattern, errors = compiled(ctx.config.get("pattern"))
        if pattern is None:
            raise SourceError(errors[0])
        text = read_text(ctx)
        return parse_list(text, pattern, under_heading(ctx.config))
