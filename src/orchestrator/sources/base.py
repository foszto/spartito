"""The task-source interface (sources/__init__.py has the registry): the adapter's
protocol, its context, the task it returns and the check of what it returned."""

from __future__ import annotations

import time
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

TITLE_CHARS = 200  # board.TITLE_CHARS: longer upstream titles are cut
DESCRIPTION_CHARS = 4000  # board.DESCRIPTION_CHARS
EXTERNAL_ID_CHARS = 200
URL_CHARS = 2000
STATUS_CHARS = 200
MAX_TASKS = 5000  # tasks one fetch may return


class SourceError(Exception):
    """A fetch that failed: nothing it read is stored."""


@dataclass(frozen=True)
class SourceContext:
    project: str
    checkout: Path  # the main checkout
    base_branch: str
    config: dict[str, Any]  # the source's table from the profile
    deadline: float  # time.monotonic() by which the fetch ends
    # The resolved credential (phase 6): a credentials.Secret, whose `value` is the secret and
    # `auth` how it logs in; None for a source without one.
    secret: Any = None
    http: Any = None  # the https-only client, sources/http.HttpClient (phase 6)

    def left(self) -> float:
        """Seconds until the deadline; raises SourceError once it has passed."""
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise SourceError("the sync's deadline passed")
        return left


@dataclass
class ExternalTask:
    external_id: str  # "PROJ-123"
    title: str
    status: str  # the source's own status
    description: str = ""
    url: str | None = None


class SourceAdapter(Protocol):
    kind: str  # "markdown-table", "issue-tracker:example"
    needs_credential: bool
    keys: tuple[str, ...]  # its own keys in a profile's [[sources]] table

    def validate(self, config: dict[str, Any]) -> list[str]: ...  # errors; no I/O

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]: ...  # read-only, complete


@dataclass
class Planned:
    """A kind the profile already knows whose adapter comes in a later phase: it validates,
    and a fetch fails saying so."""

    kind: str
    keys: tuple[str, ...]
    required: tuple[str, ...] = ()
    needs_credential: bool = False
    phase: str = "a later version"

    def validate(self, config: dict[str, Any]) -> list[str]:
        article = "an" if self.kind[:1] in "aeiou" else "a"
        return [
            f"{article} {self.kind} source needs `{name}`"
            for name in self.required
            if name not in config
        ]

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        raise SourceError(f"the {self.kind} adapter comes in {self.phase}")


def _plain(char: str) -> str:
    """A control character, a line or paragraph separator as a space; others as they are."""
    return " " if unicodedata.category(char) in ("Cc", "Zl", "Zp") else char


def one_line(text: str) -> str:
    """The text on one line: control characters and line breaks as spaces, every run of
    white space one space, stripped (an id, a title, a status, a URL)."""
    return " ".join("".join(map(_plain, text)).split())


def lines(text: str) -> str:
    """A description: line breaks kept as \\n, every other control character a space."""
    rows = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    return "\n".join("".join(map(_plain, row)).rstrip() for row in rows).strip()


def web_url(url: str | None) -> str | None:
    """An http(s) URL without white space or control characters, at most URL_CHARS; None for
    anything else."""
    if not url:
        return None
    text = url.strip()
    if not text.lower().startswith(("http://", "https://")) or len(text) > URL_CHARS:
        return None
    if any(char.isspace() or _plain(char) == " " for char in text):
        return None
    return text


def checked(tasks: Any, kind: str) -> list[ExternalTask]:
    """An adapter's result as stored: ExternalTasks with string fields cut to their limits,
    each external id once (the first wins) and not empty; id, title, status on one line
    (control characters and line breaks as spaces), a description's other control
    characters as spaces, a url only an http(s) one without white space. Raises SourceError for anything
    else, so that a broken plugin stores nothing."""
    if not isinstance(tasks, list):
        raise SourceError(f"the {kind} adapter returned {type(tasks).__name__}, not a list")
    if len(tasks) > MAX_TASKS:
        raise SourceError(f"{len(tasks)} tasks (at most {MAX_TASKS})")
    out: dict[str, ExternalTask] = {}
    for task in tasks:
        if not isinstance(task, ExternalTask):
            raise SourceError(f"the {kind} adapter returned {type(task).__name__}")
        values = (task.external_id, task.title, task.status, task.description)
        if not all(isinstance(value, str) for value in values) or not (
            task.url is None or isinstance(task.url, str)
        ):
            raise SourceError(f"the {kind} adapter returned a task with a non-text field")
        key = one_line(task.external_id)[:EXTERNAL_ID_CHARS]
        if not key or key in out:
            continue
        out[key] = ExternalTask(
            key,
            one_line(task.title)[:TITLE_CHARS],
            one_line(task.status)[:STATUS_CHARS],
            lines(task.description)[:DESCRIPTION_CHARS],
            web_url(task.url),
        )
    return list(out.values())
