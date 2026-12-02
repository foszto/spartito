"""Task sources: adapters that read tasks from outside Spartito (a task file, an issue
tracker) for a project's board (docs/project-environments-design.md §8, phases 5a to 6).

An adapter only reads: it has `validate` (the profile's table for the source, no I/O) and
`fetch` (every task, read-only), and no method that writes. Core code never names an adapter:
the profile names a registered `kind`, never a module. The built-in adapters are in BUILTIN
(the task files); `ORCH_SOURCES="kind=package.module:Class,..."` registers more, as
`ORCH_PROVIDERS` does: an issue tracker's adapter is always such a plugin.

`fetch` gets a SourceContext with its `deadline` (a time.monotonic() value): an adapter stops
when it passes. The bound that always holds is the process: every sync runs in a child that
its parent kills at the deadline (core/task_sync.py), since a Python regular expression
cannot be interrupted.

A fetch is complete or it fails (SourceError): a partial list would read as tasks removed.
"""

from __future__ import annotations

import importlib
import os
from dataclasses import dataclass, field

from .base import (
    MAX_TASKS,
    ExternalTask,
    Planned,
    SourceAdapter,
    SourceContext,
    SourceError,
    checked,
)
from .credentials import Unavailable
from .http import Refused, RetryLater
from .markdown import MarkdownList, MarkdownTable

PLUGINS_ENV = "ORCH_SOURCES"

__all__ = [
    "BUILTIN",
    "MAX_TASKS",
    "PLUGINS_ENV",
    "REGISTRY",
    "ExternalTask",
    "Planned",
    "Refused",
    "RetryLater",
    "SourceAdapter",
    "SourceContext",
    "SourceError",
    "Unavailable",
    "checked",
    "get",
    "kinds",
    "own_keys",
    "register",
]


# -- the registry ----------------------------------------------------------------------


@dataclass
class Registry:
    adapters: dict[str, SourceAdapter] = field(default_factory=dict)
    plugins: set[str] = field(default_factory=set)


REGISTRY = Registry()


def register(adapter: SourceAdapter, plugin: bool = False) -> None:
    """Add an adapter under its kind. Raises ValueError for a taken kind or one without the
    interface."""
    kind = getattr(adapter, "kind", None)
    if not isinstance(kind, str) or not kind:
        raise ValueError(f"not a source adapter: {adapter!r}")
    for name in ("validate", "fetch"):
        if not callable(getattr(adapter, name, None)):
            raise ValueError(f"source adapter {kind!r} has no {name}()")
    if kind in REGISTRY.adapters:
        raise ValueError(f"source kind {kind!r} is registered twice")
    REGISTRY.adapters[kind] = adapter
    if plugin:
        REGISTRY.plugins.add(kind)


def get(kind: str) -> SourceAdapter | None:
    return REGISTRY.adapters.get(kind)


def kinds() -> list[str]:
    return list(REGISTRY.adapters)


def own_keys(kind: str) -> tuple[str, ...]:
    adapter = get(kind)
    return tuple(getattr(adapter, "keys", ())) if adapter else ()


def _load_plugins(spec: str) -> None:
    """ORCH_SOURCES="kind=package.module:Class,...": each class is instantiated and
    registered under the kind (its own `kind` is set to it). A broken spec raises, as a
    broken ORCH_PROVIDERS does."""
    for item in filter(None, (part.strip() for part in spec.split(","))):
        kind, _, target = item.partition("=")
        module, _, attribute = target.partition(":")
        adapter = getattr(importlib.import_module(module.strip()), attribute.strip())()
        adapter.kind = kind.strip()
        register(adapter, plugin=True)


BUILTIN: tuple[SourceAdapter, ...] = (
    MarkdownTable(),
    MarkdownList(),
)
for _adapter in BUILTIN:
    register(_adapter)
_load_plugins(os.environ.get(PLUGINS_ENV, ""))
