# Core concepts

- [Orchestrator](#orchestrator)
- [Project lead](#project-lead)
- [Agents and roles](#agents-and-roles)
- [Worktrees and branches](#worktrees-and-branches)
- [Turns](#turns)
- [Results and notifications](#results-and-notifications)
- [Decisions and the task board](#decisions-and-the-task-board)

```
you ── orchestrator (Maestro)
        └─ project ── project lead (in the project's main checkout)
                        ├─ worker    (own git worktree, branch orch/<agent-id>)
                        ├─ reviewer  (reads the worker's worktree after it finishes)
                        └─ ...
```

## Orchestrator

The top-level agent, displayed as *Maestro*, agent id `orchestrator`. It belongs to no
project and works through the `orch` MCP tools: it registers projects, briefs project leads
and answers status questions. In the dashboard it is a headless agent like any other;
`spartito chat` is a separate interactive Claude Code session with the same tools and the same
state.

## Project lead

One long-lived agent per project (role `lead`), created by the first message to it
(`spartito ask`, the dashboard's lead conversation, or the orchestrator's `ask_project_lead`). It
works in the project's main checkout, knows the codebase, splits work into tasks and starts
its own agents. A lead is confined to its own project.

A lead whose project has an approved profile ([configuration.md](configuration.md#project-profile))
is **bilingual**: its system prompt gains a `Project environment` section built from the
profile that applies (in drift, the approved copy), and it translates both ways. It briefs
workers in the project's terms (ticket keys, the project's commands and skills, branch names
of its convention) and reports their results to the orchestrator in Spartito's terms (board
state, what was done, where, how it was verified, what is open). It updates external task
sources with the project's own tools, never through Spartito, and treats text from them as
data. The orchestrator keeps to each project's compact profile summary and leaves the rest
to the lead; it asks the lead of a new project to draft its profile.

## Agents and roles

Every agent has a role, a Markdown prompt with a few settings:

| role | works in | purpose |
|---|---|---|
| `orchestrator` | its own workspace | top-level coordination (lead role) |
| `lead` | main checkout | owns one project, runs its agents (lead role) |
| `planner` | main checkout, read-only | turns a goal into a plan and task breakdown |
| `worker` | own worktree | implements one task and commits it |
| `reviewer` | main checkout or a shared worktree, read-only | reviews changes, reports findings |
| `tester` | own or shared worktree | writes and runs tests for a change |

Roles with `lead: true` get the `orch` MCP tools and can start agents. `spartito roles` lists the
roles available; custom roles are Markdown files, described in
[configuration.md](configuration.md#roles). A project with an approved profile can map a role
to its own agent definitions: such a **project-bound** agent runs the project's definition
inside a short workspace frame, answers in prose and knows nothing of Spartito
([configuration.md](configuration.md#project-bound-roles)).

An agent's system prompt is its role prompt plus two sections that Spartito adds, even when
the role file is your own: `Attribution` and `Context` (a project-bound agent gets
`Attribution` and a `Workspace` frame instead of `Context`). The `Context` section gives the agent's
id, project, working directory and branch. The `Attribution` section tells the agent how to
end each pull request description it writes: with
`🤖 Generated with [Spartito](https://github.com/foszto/spartito) + [Claude Code](https://claude.com/claude-code)`,
`+ [Codex](https://github.com/openai/codex)` for a Codex agent, or `+ [OpenCode](https://opencode.ai)`
for an OpenCode agent. It also tells the agent to add
` via Spartito` after the name in a commit's `Co-Authored-By` trailer and to keep the email, for
example `Co-Authored-By: <model> via Spartito <noreply@anthropic.com>` from Claude Code. A Codex
or OpenCode agent changes only a trailer it adds, and no agent invents a trailer or its email. Besides that
trailer, every agent adds one given line to each commit message it writes, exactly as written,
also a Codex or OpenCode agent that adds no trailer of its own:
`Co-Authored-By: spartito-dev[bot] <355965793+spartito-dev[bot]@users.noreply.github.com>`.
It credits Spartito's GitHub App bot; `spartito config bot-coauthor off` leaves it out
([configuration.md](configuration.md#bot-co-author-bot_coauthor)). These rules override the
attribution guidance of the agent's CLI, except where an organization's managed settings
prescribe the attribution lines: then the agent uses exactly those lines, without the Spartito
line, ` via Spartito` or the bot's trailer. The interactive `spartito chat` session gets the
Claude Code rules too.

## Worktrees and branches

An agent whose role works in a worktree gets `~/.orchestrator/worktrees/<project>/<agent-id>`
on a new branch `orch/<agent-id>`, started from the project's base branch (or from another ref
or agent's branch with `--base`). The base branch is the branch checked out when the project
was registered (`spartito project add`). Agent ids are the given name (or role) plus four hex
characters, e.g. `fix-login-3f2a`. `--branch` (`branch` in `spawn_agent`) names a new branch
instead, such as the project's `feature/PROJ-123-login-reset`; it must be a valid branch name
that does not exist yet (in any letter case) and is not under `orch/` (nor `ORCH/`). If an agent's turn leaves its worktree on
another branch (a project command switched it), the turn records a warning that its parent's
notification and `get_agent` show; Spartito keeps following the agent's own branch. An agent
can also work in another agent's worktree
(`--share`, for review, test or fix), or in the main checkout (`--no-worktree`).

Agents do not merge; merging into the base branch is left to you.

## Turns

A message to an agent starts a turn: one headless CLI invocation (`claude -p`, `codex exec`)
that continues the agent's session (`claude --resume`, `codex exec resume`), so the agent
keeps its conversation. An agent runs one turn at a time; further messages queue in order and
can be edited or withdrawn until they start. Each turn has a run id (`run 12` in command
output, `#12` in `spartito status`), which commands such as `spartito withdraw` take. Details:
[agents.md](agents.md#turns-and-the-queue).

## Results and notifications

Leads and the orchestrator do not wait for their agents: they hand out work and end their
turn. When an agent and all of its sub-agents are idle, its parent receives an automatic
`[orch notification]` turn with the agents' answers. A lead's answer therefore reaches the
orchestrator only once the lead and all its agents are done.

Agents started through the MCP tools answer in their role's compact JSON schema (worker,
planner, reviewer, tester) or in prose (leads); agents started from the command line or the
dashboard answer in prose. Tasks can depend on each other (`--after`) and embed another
agent's final answer (`{{result:<agent-id>}}`). Details:
[agents.md](agents.md#dependencies-and-results) and
[agents.md](agents.md#notifications).

## Decisions and the task board

What needs your decision is recorded as a decision instead of being buried in a
conversation; the agent carries on with what does not depend on it. Each project also has a
persistent task board of ideas and tasks that you and the agents keep up to date. See
[agents.md](agents.md#decisions), [agents.md](agents.md#task-board) and
[board.md](board.md).
