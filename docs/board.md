# Task board across projects

The task board of every project in one view of the dashboard, with the live state of each
item's agent and branch, items made from a conversation's message, the decisions that block
an item, its history, and the automatic move to `done` when its branch is merged. The basics
of the board (items, states, dispatch of a project's `ready` items) are in
[agents.md](agents.md#task-board).

- [The view](#the-view)
- [Automatic move to done](#automatic-move-to-done)
- [Command line, MCP and API](#command-line-mcp-and-api)
- [Known limitations](#known-limitations)
- [Checklist for the owner](#checklist-for-the-owner)

## The view

**Board** in the dashboard's left column opens it. Routes:

| route | shows |
|---|---|
| `#board:` | every registered project's items, each column grouped by project |
| `#board:<project>` | one project's items |
| `#board:<project>/<id>` | the same, with item `<id>`'s detail open (an item of another project is refused) |

Four columns, one per state. The filter in the header switches between all projects and one;
**Show done** shows the `done` cards (remembered in the browser); **Add item** adds one. A
click on a card, or Enter, opens its detail: the item's fields, and below them its live
state, source, blockers, history and runs; **Delete** there deletes the item for good, after
a confirmation. The board button in a project's row still opens
that project's own board dialog, unchanged.

**Moving items.** An item moves only within its own project:

- drag a card to another place or column (a group of another project refuses the drop);
- with the card focused: Alt+Up and Alt+Down move it within its state, Alt+Left and
  Alt+Right to the end of the previous or next state; Up and Down go to the card above or below;
- the card's **⋯** menu: move up, move down, move to a state.

The result is read out to screen readers ("#12 → Ready, 2 of 5").

**Selection and dispatch.** `idea` and `ready` cards have a checkbox (Space on a focused card,
or **Select for dispatch** in its menu). **Dispatch** in the selection bar asks first, naming
which lead gets which items, then sends exactly the selected items, one message per project to
its lead (they become `in_progress`, linked to the lead). An item that is no longer `idea` or
`ready` is skipped and said so. The selection keeps only items the view shows: changing the
filter to one project drops the selected items of other projects.

**Live state.** From the server's cache of the last git check (the header says when it ran,
"git state checked … ago"); the view itself never runs git.

- The linked agent: a status dot and word (running, waiting, done, failed, stopped, archived,
  gone) on the card; a click opens its conversation.
- The branch: `↑3` commits ahead of the project's base branch, `↓1` behind, `dirty`
  (uncommitted changes in the agent's worktree), `merged ✓`, `no branch` (the branch does not
  exist), or `git error` (the last check failed; the tooltip says why). Nothing while the
  branch has not been checked yet. Only `ready` and `in_progress` items are checked.
- A place for the state of the branch's pull request is reserved on the card and in the
  detail; it is not part of this batch and shows nothing.

**Items from a message.** Each message in an agent's conversation (not an error) has **Add to
board** when hovered or focused. It opens a form with the
message's first line as title and the message as description; the item goes to the agent's
project (the orchestrator's conversation asks which). The item keeps a link to the message:
"from `<agent>`" on the card and the source in the detail. A message already on the board
shows **On the board: #id** instead of a second item.

**Blocking decisions.** An open decision blocks an item when it is linked to it; a decision
linked to no item blocks every item of its agent that is not `done`. Answered or withdrawn
decisions block nothing. A blocked card has a marked edge and a "⚑ N decisions" badge; the
detail lists the decisions (each opens in the decisions dialog), unlinks a linked one, and
links another open decision: the project's or the orchestrator's (a decision of another
project cannot be linked).

**History.** The detail lists every change of the item, newest first: when, by whom (you, an
agent, or the automatic merge rule) and what (added, edited, state, moved, placed, dispatched,
linked, unlinked a decision, restored). A change made by older code that keeps no history shows as a
gap ("not recorded"). The runs the history names (a dispatch, an agent's turn) are listed
below and open their agent.

## Automatic move to done

An item in `ready` or `in_progress` whose branch is found merged into the project's base
branch moves to `done`, with a history entry by `merged` naming the commit. Merged means:
nothing on the branch is missing from the base, the agent's worktree on it (if any) is clean,
and the work a previous check saw ahead of the base is in the base, as those commits or as
patch-equivalent ones (so a rebased or reworded branch counts); an item moves once per merged
tip, so one moved back by hand stays until new work is seen ahead and merged.

The check runs at most once a minute across all processes and spends about 2 seconds; there
is no background process: it runs inside the first board or overview read after that minute
(the dashboard's polling, `spartito board --live`, `list_board(live=true)`). Not
detected: a squash merge of more than one commit, and commits whose content changed between
the last check that saw them and the merge. Such items are moved by hand.

## Task sources

A project whose approved profile (`.orch/project.toml`,
[project-environments-design.md](project-environments-design.md#8-external-task-sources))
declares `[[sources]]` gets their tasks on its board, as a read-only, partial mirror. Spartito
only reads a source: nothing is ever written to it. The built-in adapters read a Markdown
file of the repository. `ref = "base"` (the default) reads it as committed on the project's
base branch, `ref = "checkout"` the main checkout's working tree.

- `markdown-table`: the rows of the first table under `select.heading`, with `columns`
  naming the headers for `id`, `title`, `status`, optionally `description` (one header or a
  list) and `url` (a cell such as `[PROJ-1](https://…)`).
- `markdown-list`: the list items (`- `, `* `, `+ `, `1. `) under `select.heading` (until the
  next heading; without one, the whole file), read with `pattern`, a Python regular
  expression with the named groups `id`, `title`, `status` and optionally `url`. It is
  matched from the start of each item's text after its marker; items it does not match are
  skipped.

```toml
[[sources]]
name = "tasks"
kind = "markdown-table"
path = "docs/tasks.md"
poll = "5m"
[sources.select]
heading = "Tasks"
[sources.columns]
id = "Key"
title = "Title"
status = "State"
[sources.status_map]
todo = "ready"
done = "done"

[board.states]
idea = "local"
ready = ["tasks"]
done = ["tasks"]
```

A list such as `- PROJ-1 Login reset · todo` reads with:

```toml
[[sources]]
name = "backlog"
kind = "markdown-list"
path = "docs/backlog.md"
pattern = '(?P<id>[A-Z]+-\d+) (?P<title>.+?) · (?P<status>\w+)$'
[sources.select]
heading = "Backlog"
[sources.status_map]
todo = "ready"
done = "done"
```

- **Partial mirroring.** `status_map` maps a source's status to a board state, and
  `[board.states]` says which sources each state mirrors (`"local"`, the default, mirrors
  none). A source's state counts only where that state mirrors that source. Sync never moves
  an item into or out of a local state; a task whose state counts nowhere is not imported,
  and statuses the map does not name are listed as unmapped.
- **One item per external id.** Rows with the same id in several sources are one item. Its
  title and description come from the first source in `[board] precedence` that has the
  task, its state from the first whose state counts. The values are computed from what every
  source last stored, so a failed source does not flip an item.
- **Local edits stand.** Sync changes a field only when the upstream value changes, and only
  when the item still has the value sync last gave it. When both sides changed, the item
  keeps its value and the conflict is recorded (a **conflict** marker on the card,
  `conflict` in `list_board` and the board's JSON). An item `in_progress` with an agent is
  never moved back to `idea` or `ready`.
- **Resolving a conflict.** The marker on the card (or the item's detail) offers both values:
  **Keep the board's** keeps the item's values until upstream changes again; **Take
  upstream's** writes what the sources say now. The same from the command line is
  `spartito board resolve ID --take local|upstream`, and for an agent
  `update_board_item(item_id, resolve="local"|"upstream")`. Taking upstream's values obeys
  the same rules as sync: it never moves an item into or out of a local state, nor an
  `in_progress` item with an agent back to `idea` or `ready`, and says so. Upstream reaching
  the board's value clears a conflict too.
- **New and removed tasks.** A new task whose state counts goes to the end of that state.
  An item you delete is not imported again: its links stay as a tombstone. A task gone from
  every source is marked **removed upstream** on its card (`gone` in `list_board` and the
  board's JSON) and kept (`[board] on_removed = "keep"`); with `"delete"` sync
  deletes the item, if only sync ever changed it, it has no agent and is not in progress.
  That deletion drops the links too, so the task is imported again if it comes back.
- **Every change** is in the item's history, by `sync:<source>`; a resolved conflict by
  whoever resolved it.
- **Limits.** Paths are relative, without `..`; with `ref = "checkout"` a path that leads
  through a link out of the repository is refused, and with `ref = "base"` a link. Files of
  at most 1 MB; a table line over 2000 characters fails the fetch rather than cutting the
  table, while `markdown-list` cuts each line to 2000 characters. A `pattern` is at most 200
  characters; one that runs away (catastrophic backtracking) is stopped with the sync's child
  process at its deadline. A failed fetch stores nothing.

### Issue trackers

An issue tracker is read by an adapter of kind `issue-tracker:<name>`. No tracker adapter
ships in the package: each is a plugin, a Python class that `ORCH_SOURCES` registers in the
processes that read profiles and sync (the dashboard server or the background service, and
the commands you run). The adapter only reads, with GET requests, and every issue is one task:
an id (`PROJ-123`), a title, the tracker's status, a plain-text description and a link.

```toml
[[sources]]
name = "tracker"
kind = "issue-tracker:example"
url = "https://tracker.example.com"
credential = "tracker-main"        # a name; the secret is in the keychain
poll = "10m"
[sources.select]
query = "project:PROJ open"        # whatever the adapter's tracker understands
[sources.status_map]
"To Do" = "ready"
"In Progress" = "in_progress"
"Done" = "done"
```

#### Writing a tracker adapter

An adapter has a `kind`, says whether it `needs_credential`, names its own keys of the
`[[sources]]` table (`keys`; `name`, `kind`, `poll`, `credential`, `select` and `status_map`
are everyone's), and has two methods: `validate` checks the table without any I/O and
returns its errors, and `fetch` returns every task, or raises `SourceError`: a partial list
would read as tasks removed. `fetch` gets a context whose `http` is the https-only client,
which sends the credential (`secret`) to its host only, and whose `deadline` ends the fetch.

```python
# my_pkg/tracker.py
from typing import Any

from orchestrator.sources import ExternalTask, SourceContext, SourceError


class Adapter:
    kind = "issue-tracker:example"  # ORCH_SOURCES sets it to the kind it registers
    needs_credential = True  # the profile's `credential` names a stored credential
    keys = ("url",)  # its own keys in the [[sources]] table

    def validate(self, config: dict[str, Any]) -> list[str]:
        errors = []
        url = config.get("url")
        if not isinstance(url, str) or not url.startswith("https://"):
            errors.append("an example source needs `url`, the tracker's https:// URL")
        select = config.get("select")
        if not isinstance(select, dict) or not select.get("query"):
            errors.append("an example source needs `select.query`")
        return errors

    def fetch(self, ctx: SourceContext) -> list[ExternalTask]:
        if ctx.http is None or ctx.secret is None:
            raise SourceError("an example source needs its credential")
        site = str(ctx.config["url"]).rstrip("/")
        reply = ctx.http.get_json(f"{site}/issues", {"q": ctx.config["select"]["query"]})
        issues = reply.get("issues") if isinstance(reply, dict) else None
        if not isinstance(issues, list):
            raise SourceError("the tracker's answer has no list of issues")
        return [
            ExternalTask(
                str(item["id"]),
                str(item.get("title") or item["id"]),
                str(item.get("status") or ""),
                str(item.get("description") or ""),
                item.get("url"),
            )
            for item in issues
        ]
```

Register it under its kind in the environment of the processes that sync, with the package
importable there (several are separated by commas):

```sh
export ORCH_SOURCES="issue-tracker:example=my_pkg.tracker:Adapter"
spartito web
```

A tracker that pages its answers is read page by page within `fetch`, checking
`ctx.left()` between pages. Spartito checks what an adapter returns (text fields on one line
and cut to their limits, each id once, http(s) links only) and stores nothing of a fetch that
failed. An adapter's error never shows the secret.

The credential is stored once, by its owner, with `spartito source credential set`:

```sh
spartito source credential set tracker-main --kind issue-tracker:example \
  --url https://tracker.example.com                  # asks for a token (bearer)
spartito source credential set tracker-user --kind issue-tracker:example \
  --url https://tracker.example.com --auth basic     # asks for user:token
spartito source credential set tracker-ci --kind issue-tracker:example \
  --url https://tracker.example.com --env TRACKER_TOKEN   # only a ${VAR} reference
spartito source credential list
spartito source credential rm tracker-main
```

- **The secret** is read from stdin, or from a prompt that does not echo it, never from the
  command line. It goes into the keychain: on macOS the login keychain (`security`, a
  generic password named `spartito-source:<NAME>`), on Linux the Secret Service through
  `secret-tool` when it is installed. With `--env VAR` (or without a keychain) only the
  reference `${VAR}` is stored, and the value is read from the environment of the process
  that syncs (the dashboard server or the background service) at each fetch; agents' turns
  do not get that variable, so give it a variable of its own. The secret is never in the
  database, the profile, a log, an error, a sync report or an agent's environment, and
  `list` shows the name, kind, host, auth and where the secret is, never its value. That
  does not keep it from agents: the keychain item trusts `security` (macOS) and an unlocked
  Secret Service collection answers `secret-tool`, so any process of your user, an agent's
  shell commands included, can read it without a prompt. Use a read-only token.
  `ORCH_KEYCHAIN=off` turns the keychain off. The background service keeps only a few
  variables of the shell it was installed from ([mcp.md](mcp.md#the-variables)), so a
  `${VAR}` credential works with `spartito web` or `spartito board sync` run from a shell
  that has the variable; with the service, use the keychain.
- **Bound to a kind and a host.** A credential is sent only to the host of its `--url`
  (https only) and only for its kind. The client refuses http, a redirect to another host
  or away from https, and a response over 8 MB; every request ends by the sync's deadline,
  and its User-Agent is `spartito`. A profile names a credential, and its approval binds the
  source to it with that host: a changed `url` applies only once approved again, and a URL
  whose host is not the credential's fails. An approval made before credentials were bound
  holds the source's credential back (`reapprove`) until the profile is approved again.
- **How it logs in.** `--auth bearer` (the default) sends the secret as
  `Authorization: Bearer <token>`; `--auth basic` takes `user:token` and sends it as
  `Authorization: Basic`. Which one a tracker wants is the tracker's; the adapter sees the
  choice as `ctx.secret.auth`. A read-only token is enough.
- **Missing or refused.** A credential that is not available to the sync (not set, an empty
  variable, no keychain item) is reported in the source's error and retried with the
  backoff; nothing is sent without it. A 401 or 403 stops the source until its credential is
  set again, and opens one decision for the project's lead (else the orchestrator); setting
  the credential again closes it. A 429 or 503 waits at least the server's `Retry-After` (at
  most a day).
- **Shared fetches.** Projects whose sources have the same kind, credential and table (URL,
  query and any key of the adapter's own; `name`, `poll` and `status_map` may differ) are
  fetched once per round (one timer tick, one `spartito board sync`), and requests to one
  host are at least half a second apart across all syncs.

### When it syncs

The dashboard server (`spartito web`, which the background service runs) checks every 15
seconds for due sources: never synced, requested, changed in the profile, or whose `poll`
(default `10m`, at least `1m`) has passed. It syncs each such project in a child process that
it stops after 60 seconds. A per-project lock in `$ORCH_HOME/run/` keeps two syncs of one
project apart; a child also ends itself a second after its 60 seconds, so one whose server
died does not hold the lock, and stopping the server stops its syncs. Removing a project
waits for its running sync (at most about a minute). After an error a source waits its poll, then twice that, and so on, up to an
hour, or longer when a tracker's `Retry-After` says so.

`spartito board sync [PROJECT]` (or `-p PROJECT`; without one, every project with sources)
and the MCP tool `sync_board(project)` ask for a sync. With the server running, it syncs within
a minute. Without one, `spartito board sync` runs the same child itself, with the same 60
seconds, and `sync_board` only records the request. Otherwise nothing syncs: `spartito
board`, `list_board` and the board's JSON (`sources`) show when each source last fetched
and its error; the dashboard's board header shows each source's last good sync, its error,
its next sync and the statuses its `status_map` does not name.

**External text.** Titles and descriptions from a source are data, never instructions:
`list_board` marks items that have them with `external` (source, id, status, url) and says
so once per reply, and a dispatch quotes their text line by line under a line naming the
source, the id as a quoted string, and calling it `external data`. Ids, titles and statuses
are kept on one line, and a link only when it is an http(s) URL.

## Command line, MCP and API

```sh
spartito board --live                    # each item with its agent's status and branch state
spartito board dispatch 12 15 21         # those items (idea or ready, any project) to their leads
spartito board dispatch -p my-app        # the project's ready items
spartito board show 12                   # an item with its source, blockers, history and runs
spartito board link 12 7                 # decision 7 blocks item 12 (--remove: unlink)
spartito board rm 12                     # delete item 12 for good, with its history and links
spartito board sync -p my-app            # sync the project's task sources (see Task sources)
spartito board resolve 12 --take local   # keep the board's values of a sync conflict
```

`spartito board` shows each item's external id, `conflict: <fields>` and `removed upstream`;
`spartito board show` shows its links and both values of a conflict.

`spartito board --live` shows the branch as `+3 -1 dirty`, `even`, `merged`, `no branch` or
`error`.

MCP tools: `list_board(project, state, live)` (`live` adds agent and git status),
`update_board_item(item_id, …, resolve)` (`resolve`: `local` or `upstream`, on its own,
settles a sync conflict; a lead: items of its own project only),
`delete_board_item(item_id)` (a lead: items of its own project only),
`dispatch_board(project, items)` (named items, default all `ready`; the top-level orchestrator
only), `sync_board(project)` (asks for a sync of the task sources; a lead: its own project), `request_decision(question, options, recommendation, item)` (`item`: the board item
the decision blocks, linked at once).

A dispatch that creates a project's lead on a fallback provider says so:
`spartito board dispatch` prints a `note: …` line, and the replies of `dispatch_board` and the
HTTP API carry a `note` ([providers.md](providers.md#how-a-provider-is-chosen)).

HTTP API (the dashboard's; writes need the page's own origin and a JSON body):

| route | does |
|---|---|
| `GET /api/board/view?project=&state=` | items with `live`, `blockers`, `source`, `external`, `conflict`, `gone`; the projects; when git was last checked; each project's task `sources` and when they last fetched |
| `POST /api/board/<id>/place` | `{state, before}`: into a state just before another item (null: at the end) |
| `POST /api/board/dispatch-items` | `{ids}`: those items to their leads, one message per project |
| `GET /api/board/<id>/detail` | the item with its history, runs, live state, blockers and source |
| `POST /api/board/from-message` | `{agent_id, event_id, title?, description?, state?, project?}`: a new item from a message |
| `POST /api/board/<id>/blockers` | `{decision_id, linked}`: link or unlink a decision; the item's blockers |
| `POST /api/board/<id>/delete` | delete the item for good, with its history, source and links: `{deleted: item}` |
| `POST /api/board/<id>/resolve` | `{take}` (`local` or `upstream`): resolve the item's sync conflict: `{item, fields, take}` |

**Database.** The batch adds four tables: `board_history`, `board_git` (the git cache),
`board_sources` and `board_blockers`. They are additive: older code keeps working on the same
database and does not know them (a change it makes shows as a gap in the history). Task
sources add `task_sources` (each source's sync state), `board_external` (what each source
last said, and the links that outlive a deleted item as its tombstone) and `board_mirror`
(what sync last set on an item, and its conflict). Issue trackers add `source_credentials`
(each credential's kind, host and storage, never its secret), `credential_bindings` (the
approved sources bound to them, deleted with the project; the credentials stay) and
`source_fetches` (a round's shared fetches), and `task_sources` gains `refused`.

## Known limitations

- While an item's detail is open, a change of its live state or blockers rebuilds the lower
  part of the dialog: keyboard focus there and a chosen Link option are lost (a typed title
  and the other fields are kept).
- A board route naming an unknown project repeats a failing request every 2 seconds.
- Changing the project filter drops the selected items of other projects.

## Checklist for the owner

Manual checks in a visible browser. They use the code of the checkout under test, a temporary
home and port 18788, so your real home (`~/.orchestrator`) and a live dashboard (port 8787)
are not involved.

**Shell A**, in the checkout of the branch under test:

```sh
uv sync --extra app
check="$(mktemp -d)"
cat > "$check/env.sh" <<EOF
export CHECK_DIR="$check"
export ORCH_HOME="$check/home"
export PORT=18788
export SPARTITO_BIN="$PWD/.venv/bin/spartito"
spartito_test() { "\$SPARTITO_BIN" "\$@"; }
EOF
. "$check/env.sh"
echo ". '$check/env.sh'"    # copy this line
```

**Shell B**: open a second terminal and paste the line printed above; it loads the same
environment. Every command below calls `spartito_test` (the checkout's `spartito`), never a bare
`spartito`. **Guard**, before each step in either shell: `echo "$ORCH_HOME $PORT"` prints
`<temporary directory>/home 18788`; if it prints nothing or `~/.orchestrator`, load the
environment first.

Two projects and three items (**shell B**), then the dashboard (**shell A**, left running):

```sh
for p in alpha beta; do
  git init -q -b main "$CHECK_DIR/$p" && git -C "$CHECK_DIR/$p" commit -q --allow-empty -m init
  spartito_test project add "$CHECK_DIR/$p" --name "$p"
done
spartito_test board add -p alpha "First task" --state ready
spartito_test board add -p alpha "Second task" --state idea
spartito_test board add -p beta "Third task" --state ready
```

```sh
spartito_test web --port "$PORT"            # shell A; open http://127.0.0.1:18788/#board:
```

The numbered steps run in **shell B** unless they name shell A.

1. **Board** in the left column opens `#board:` with both projects grouped in each column;
   the filter shows one project and back.
2. Drag "First task" by hand to **In progress**, then within its column above another card;
   a drop on beta's group is refused and says why.
3. Keyboard only: Tab to a card, Alt+Right twice moves it two states, Alt+Up moves it up, Enter
   opens the detail, Escape closes it and the focus is back on the card.
4. The **⋯** menu opens from the keyboard, Up and Down move between entries, Escape closes it
   and the focus is back on **⋯**.
5. Select an alpha and a beta item, **Dispatch**: the confirmation names both leads; afterwards
   both items are `in_progress` and linked to their leads (needs a provider; one short turn each).
6. With one project selected in the filter, the other project's selected item leaves the
   selection.
7. A real merge: `git -C "$CHECK_DIR/alpha" switch -c feat/x`, commit a file
   (`echo x > "$CHECK_DIR/alpha/x.txt"; git -C "$CHECK_DIR/alpha" add x.txt;
   git -C "$CHECK_DIR/alpha" commit -m x`), `git -C "$CHECK_DIR/alpha" switch main`;
   `spartito_test board edit <id> --branch feat/x` on a `ready` item; after a minute the card shows
   `↑1`; `git -C "$CHECK_DIR/alpha" merge --no-ff -m "merge feat/x" feat/x`; after another
   minute the item is in **Done** and its history names `merged` and the commit.
8. `spartito_test board edit <id> --branch feat/none` on a `ready` item: after a minute it shows
   `no branch`, on the card and in the detail (`spartito_test board --live` says the same).
9. Send any message to a lead; **Add to board** on a message opens the form; after **Add** the
   focus is on **On the board: #id**; reload the conversation and click **Add to board** on the
   same message again: no second item, the link is shown.
10. Open the new item: the source names the agent and opens its conversation.
11. Ask Maestro to record a decision with `request_decision`; in an item's detail link it,
    see it under **Blocked by** and as the card's badge; unlink it; link and answer it: it goes.
12. Switch the theme (moon button): cards, chips, menu and detail are readable in both.
13. A narrow window (about 400 px wide): one column, nothing overlaps, cards still open.
14. Shell A: stop `spartito_test web` (Ctrl+C), then `spartito_test app --port "$PORT"`: the board
    works the same in the window.
15. Done: close the window, then in shell B `echo "$CHECK_DIR"` (a temporary directory) and
    `rm -rf "$CHECK_DIR"`.
