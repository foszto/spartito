"""The sync child: `python -m orchestrator.sync PROJECT [--deadline SECONDS] [--force]
[--tick ROUND]` (ROUND: the timer's tick or the `board sync` whose fetches it shares).

Started by core/task_sync.run_child (the dashboard server's timer, or `spartito board sync`
with no server running), which kills it at the deadline; an alarm ends it a second later by
itself, so that a child whose parent died does not hold the project's lock for ever. It syncs one project's task
sources under the project's lock and prints its report as one JSON line; exit code 3 when
another process holds the lock.
"""

from __future__ import annotations

import json
import math
import signal
import sys
import time

from .core import task_sync
from .store import Store

# The fetch stops this long before the parent's kill, so that an adapter that watches the
# context's deadline fails cleanly (and its failure is recorded) rather than being killed.
MARGIN_SECONDS = 1.0
ALARM_GRACE = 1  # seconds past the deadline the child's own alarm ends it


def main(argv: list[str]) -> int:
    if not argv:
        print(
            "usage: python -m orchestrator.sync PROJECT [--deadline S] [--force]", file=sys.stderr
        )
        return 2
    name, rest = argv[0], argv[1:]
    seconds = task_sync.DEADLINE_SECONDS
    if "--deadline" in rest:
        seconds = float(rest[rest.index("--deadline") + 1])
    tick = rest[rest.index("--tick") + 1] if "--tick" in rest else None
    # Its own hard limit, whoever is (or is no longer) there to kill it: SIGALRM at its
    # default disposition ends the process in the kernel, even inside a regular expression
    # or a C call, and the operating system releases the project's lock with it.
    signal.signal(signal.SIGALRM, signal.SIG_DFL)
    signal.alarm(math.ceil(seconds) + ALARM_GRACE)
    deadline = time.monotonic() + max(0.1, seconds - MARGIN_SECONDS)
    report = task_sync.sync_project(Store(), name, deadline, force="--force" in rest, tick=tick)
    print(json.dumps(report))
    return task_sync.BUSY if report.get("busy") else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
