"""Task-source adapters for the tests: registered in a child with
ORCH_SOURCES="slow=fakesource:Slow" (PYTHONPATH has this folder), and in the test's own
process with sources.register."""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any

from orchestrator.sources import ExternalTask, SourceContext, SourceError


class Slow:
    """Hangs in a way the deadline cannot interrupt (as a catastrophic regex would)."""

    kind = "slow"
    needs_credential = False
    keys = ("seconds",)

    def validate(self, config: dict[str, Any]) -> list[str]:
        return []

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        if mark := os.environ.get("FAKE_SOURCE_STARTED"):  # the test waits for this file
            Path(mark).write_text(str(os.getpid()))
        time.sleep(float(ctx.config.get("seconds", 30)))
        return []


class Broken:
    kind = "broken"
    needs_credential = False
    keys = ()

    def validate(self, config: dict[str, Any]) -> list[str]:
        return []

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        raise SourceError("the source is down")


class Picky:
    """Validates its own key: what a plugin's `validate` adds to lint."""

    kind = "picky"
    needs_credential = False
    keys = ("colour",)

    def validate(self, config: dict[str, Any]) -> list[str]:
        return [] if config.get("colour") in ("red", "blue") else ["colour must be red or blue"]

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        return [ExternalTask("P-1", "picked", "todo")]
