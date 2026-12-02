"""Dispatching work: creating agents (the project lead, the orchestrator), queueing their
turns with dependencies, and withdrawing or editing a queued message."""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import replace
from typing import Any, Protocol

from .. import bindings, config, git, providers, roles, settings
from ..errors import OrchestratorError
from ..models import COMPACT, MESSAGE, NOTIFICATION, NOTIFY_MODES, Agent, Project, Run, RunStatus
from ..store import ANYONE, Store
from ..timeline import AgentRuns
from . import availability, grants


class Facade(Protocol):
    """What these functions use of the facade (they are its methods)."""

    store: Store

    def project(self, name: str) -> Project: ...

    def agent(self, agent_id: str) -> Agent: ...

    def create_agent(
        self,
        project_name: str,
        *,
        name: str | None = None,
        role: str = "worker",
        provider: str | None = None,
        model: str | None = None,
        effort: str | None = None,
        worktree: bool | None = None,
        share_with: str | None = None,
        base: str | None = None,
        parent_id: str | None = None,
        permission: str | None = None,
        capabilities: dict[str, bool] | None = None,
        granter: Agent | None = None,
        branch: str | None = None,
    ) -> Agent: ...

    def send(
        self,
        agent_id: str,
        message: str,
        after: list[str | int] | None = None,
        output_schema: dict[str, Any] | None = None,
        role_schema: bool = False,
        sender: str | None = None,
        notify: str = "each",
        capabilities: dict[str, bool | None] | None = None,
        granter: Agent | None = None,
    ) -> Run: ...

    def _cause(self, sender: str | None) -> int | None: ...

    @staticmethod
    def _check_notify(notify: str) -> None: ...

    @staticmethod
    def role_schema(role: str, project_path: str | None) -> dict[str, Any] | None: ...

    @staticmethod
    def _orchestrator_draft(provider: str | None = None, wait: bool = True) -> Agent: ...

    def _resolve_after(self, after: list[str | int] | None) -> list[int]: ...

    def run_ended(self, run_id: int, agent_id: str, recheck: bool = False) -> None: ...

    def _launch(self, run: Run) -> None: ...


LEAD_ROLE = "lead"
SCHEMA_IGNORED = (
    "output_schema ignored: a project-bound worker answers in prose (its final message is"
    " the result)"
)
ORCHESTRATOR_ID = "orchestrator"
WITHDRAWN_PREVIEW_CHARS = 80  # of a withdrawn message, in the agent's info event

# A provider fallback at an agent's creation, noted on its first run (an info event) by
# `send`, which follows the creation in the same process. Per process, not stored.
_first_run_notes: dict[str, str] = {}


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:32] or "agent"


RESERVED_PREFIX = "orch/"


def check_branch(orch: Facade, project: Project, branch: str) -> None:
    """A branch an agent's worktree may be created on: a valid, new branch name, not under
    `orch/` (Spartito's own) and not another agent's. Compared without case, as on a
    case-insensitive filesystem `ORCH/x` is a file under refs/heads/orch/ and `Feature/a`
    the ref of `feature/a`. Raises OrchestratorError."""
    folded = branch.casefold()
    reserved = RESERVED_PREFIX.casefold()
    if not git.valid_branch(branch) or folded.startswith(reserved) or folded == reserved[:-1]:
        raise OrchestratorError(
            f"branch {branch!r} is not allowed: a valid branch name, not under {RESERVED_PREFIX}"
            " (in any case)"
        )
    try:
        git.git(project.path, "check-ref-format", "--branch", branch)
    except git.GitError:
        raise OrchestratorError(f"branch {branch!r} is not a valid branch name") from None
    if git.branch_exists(project.path, branch):
        raise OrchestratorError(f"branch {branch!r} exists already; name a new one")
    listed = git.git(project.path, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    for existing in listed.split():
        if existing.casefold() == folded:
            raise OrchestratorError(
                f"branch {branch!r} differs only in case from the existing {existing!r};"
                " name a new one"
            )
    for agent in orch.store.list_agents(project.name):
        if agent.branch is not None and agent.branch.casefold() == folded:
            raise OrchestratorError(f"branch {branch!r} belongs to another agent ({agent.branch})")


def create_agent(
    orch: Facade,
    project_name: str,
    *,
    name: str | None = None,
    role: str = "worker",
    provider: str | None = None,
    model: str | None = None,
    effort: str | None = None,
    worktree: bool | None = None,
    share_with: str | None = None,
    base: str | None = None,
    parent_id: str | None = None,
    permission: str | None = None,
    capabilities: dict[str, bool] | None = None,
    granter: Agent | None = None,
    branch: str | None = None,
) -> Agent:
    """Register an agent. Its worktree is created lazily, when its first run starts.

    `capabilities`: the agent's own setting ({name: bool}), given by `granter` (the agent
    that starts it; None: the owner), checked as grants.granted does; one its provider does
    not support is kept, and `provider_note` says so.

    A role the project's approved profile maps (bindings.py) binds the agent to the
    project's own definition for its provider, stored on it (`binding`) so that a later
    profile change does not reach it; without one the role's `missing` rule decides (the
    Spartito role with a note, another provider's prompt, or a refusal).

    `branch`: the worktree's branch instead of `orch/<agent id>` (check_branch)."""
    project = orch.project(project_name)
    try:
        role_def = bindings.load_role(role, project.path)
    except KeyError as exc:
        raise OrchestratorError(str(exc.args[0])) from None
    choice = availability.choose(
        provider,
        [
            (role_def.provider, f"the {role} role's provider"),
            (project.default_provider, "the project's default"),
        ],
    )
    provider_name = choice.provider
    if model:
        try:
            settings.check_model(model)
        except ValueError as exc:
            raise OrchestratorError(str(exc)) from None
    if effort and effort not in providers.get(provider_name).efforts:
        allowed = ", ".join(providers.get(provider_name).efforts)
        raise OrchestratorError(f"{provider_name} has no effort '{effort}' (use: {allowed})")
    binding, binding_note = None, None
    if role_def.binding is not None:
        takes = getattr(providers.get(provider_name), "project_agents", None)
        own_definition = role_def.binding.definitions.get(provider_name)
        if takes == bindings.WORKTREE and own_definition is not None:
            # The worktree does not exist yet: its file is checked at each turn
            # (roles.for_agent).
            chosen = bindings.Choice(own_definition, takes)
        else:
            try:
                chosen = bindings.choose(role_def.binding, provider_name, takes)
            except bindings.Refused as exc:
                raise OrchestratorError(str(exc)) from None
        binding_note = chosen.note
        if chosen.definition is None:  # `builtin`: the Spartito role, as without a profile
            try:
                role_def = roles.load(role, project.path)
            except KeyError:
                raise OrchestratorError(
                    f"{chosen.note}, but there is no Spartito role '{role}'"
                ) from None
        else:
            binding = role_def.binding
    if parent_id:
        orch.agent(parent_id)
    draft = Agent(id="", project=project.name, name="", role=role, provider=provider_name, cwd="")
    own = grants.granted(orch, draft, capabilities or {}, granter)

    agent_id = f"{slug(name or role)}-{uuid.uuid4().hex[:4]}"
    own_worktree = not share_with and (role_def.worktree if worktree is None else worktree)
    if branch is not None:
        if not own_worktree:
            raise OrchestratorError("`branch` needs a worktree of the agent's own")
        check_branch(orch, project, branch)
    base_ref = None
    if share_with:
        cwd = orch.agent(share_with).cwd
    elif own_worktree:
        branch = branch or f"orch/{agent_id}"
        base_agent = orch.store.get_agent(base) if base else None
        base_ref = (base_agent.branch if base_agent else base) or project.base_branch
        cwd = str(config.worktrees_dir(project.name) / agent_id)
    else:
        cwd = project.path
    agent = orch.store.add_agent(
        Agent(
            id=agent_id,
            project=project.name,
            name=name or role,
            role=role,
            provider=provider_name,
            cwd=cwd,
            parent_id=parent_id,
            model=model or None,
            effort=effort,
            branch=branch,
            base_ref=base_ref,
            permission=permission,
            capabilities=json.dumps(own) if own else None,
            binding=binding.to_json() if binding else None,
        )
    )
    agent = _noted(agent, "; ".join(filter(None, (choice.note, binding_note))) or None)
    if unsupported := grants.unsupported_note(provider_name, own, orch.store):  # the runner too
        agent.provider_note = "; ".join(filter(None, (agent.provider_note, unsupported)))
    return agent


def _noted(agent: Agent, note: str | None) -> Agent:
    """The new agent with its provider note, kept for its first run as well."""
    if note:
        _first_run_notes[agent.id] = note
    agent.provider_note = note
    return agent


def send(
    orch: Facade,
    agent_id: str,
    message: str,
    after: list[str | int] | None = None,
    output_schema: dict[str, Any] | None = None,
    role_schema: bool = False,
    sender: str | None = None,
    notify: str = "each",
    capabilities: dict[str, bool | None] | None = None,
    granter: Agent | None = None,
) -> Run:
    """Queue a turn for an agent and start its runner. Returns immediately.

    With `role_schema` and no `output_schema` the agent's role default schema applies.
    `sender` is the agent that sends it (None: the user); when that is the agent's
    parent, `notify` says when it is woken: `each` once this agent is done, `all` once
    all its agents are. The sender's running turn is recorded as the run's cause.
    `capabilities`: changes to the agent's own setting ({name: True|False|None}) made by
    `granter` (None: the owner) before the message is queued, so they hold from this turn
    on (grants.set_agent_capabilities); a refused change queues nothing.
    """
    agent = orch.agent(agent_id)
    orch._check_notify(notify)
    ignored = None
    if agent.binding is not None:  # a project-bound worker answers in prose
        ignored = SCHEMA_IGNORED if output_schema is not None else None
        output_schema = None
    elif output_schema is None and role_schema:
        project = orch.store.get_project(agent.project) if agent.project else None
        output_schema = orch.role_schema(agent.role, project.path if project else None)
    depends_on = orch._resolve_after(after)
    if capabilities:
        grants.set_agent_capabilities(orch, agent.id, capabilities, granter)
    run = orch.store.add_run(
        agent.id,
        message,
        depends_on,
        output_schema,
        kind=MESSAGE,
        sender=sender,
        notify=notify,
        cause_run=orch._cause(sender),
    )
    if note := _first_run_notes.pop(agent.id, None):
        orch.store.add_event(run.id, agent.id, "info", note)
    if ignored:
        orch.store.add_event(run.id, agent.id, "info", ignored)
    orch._launch(run)
    return run


def _cause(orch: Facade, sender: str | None) -> int | None:
    running = orch.store.running_run(sender) if sender else None
    return running.id if running else None


def _check_notify(notify: str) -> None:
    if notify not in NOTIFY_MODES:
        raise OrchestratorError(f"notify must be one of: {', '.join(NOTIFY_MODES)}")


def spawn(orch: Facade, project_name: str, task: str, **options: Any) -> tuple[Agent, Run]:
    after = options.pop("after", None)
    output_schema = options.pop("output_schema", None)
    sender = options.pop("sender", None)
    notify_mode = options.pop("notify", "each")
    orch._check_notify(notify_mode)
    explicit = output_schema is not None
    if options.pop("role_schema", False) and output_schema is None:
        # Resolved before the agent exists, so a broken schema leaves no agent behind. The
        # Spartito role's: a mapped role without a definition for the agent's provider may
        # fall back to it.
        path = orch.project(project_name).path
        output_schema = orch.role_schema(options.get("role") or "worker", path)
    agent = orch.create_agent(project_name, **options)
    if agent.binding is not None:
        if explicit:
            agent.provider_note = "; ".join(filter(None, (agent.provider_note, SCHEMA_IGNORED)))
        output_schema = None
    return agent, orch.send(agent.id, task, after, output_schema, sender=sender, notify=notify_mode)


def role_schema(role: str, project_path: str | None) -> dict[str, Any] | None:
    """The role's default output schema for agent-to-agent handoff (None: free text)."""
    try:
        spartito = roles.load(role, project_path)
    except KeyError as exc:
        if project_path and bindings.mapping(project_path, role) is not None:
            return None  # a slot only the project's profile defines: prose
        raise OrchestratorError(str(exc.args[0])) from None
    try:
        return roles.output_schema(spartito, project_path)
    except roles.SchemaError as exc:
        raise OrchestratorError(str(exc)) from None


def lead(
    orch: Facade, project_name: str, adopt: str | None = None, provider: str | None = None
) -> Agent:
    """The project's own agent: works in the main checkout and may run sub-agents.

    `adopt`: the headless orchestrator asking; a lead created before it existed (no
    parent) becomes its child, so that the orchestrator is notified about it. `provider`:
    the lead's provider when it is created now (default: the project's); a lead that
    exists on another one keeps it, and its `provider_note` says so.
    """
    for agent in orch.store.list_agents(orch.project(project_name).name):
        if agent.role == LEAD_ROLE and agent.parent_id in (None, ORCHESTRATOR_ID):
            if adopt == ORCHESTRATOR_ID and agent.parent_id is None:
                orch.store.set_parent(agent.id, ORCHESTRATOR_ID)
                agent.parent_id = ORCHESTRATOR_ID
            if provider and provider != agent.provider:
                agent.provider_note = (
                    f"the lead already runs on {agent.provider}, not {provider}: an existing"
                    " lead keeps its provider until it is moved"
                )
            return agent
    parent = ORCHESTRATOR_ID if orch.store.get_agent(ORCHESTRATOR_ID) else None
    return orch.create_agent(
        project_name, name="lead", role=LEAD_ROLE, parent_id=parent, provider=provider
    )


def orchestrator(orch: Facade, provider: str | None = None) -> Agent:
    """The headless top-level orchestrator agent (the one the dashboard talks to).

    It belongs to no project, works in the orchestrator workspace and reaches every
    project through the MCP tools. `spartito chat` is a separate, interactive session.
    `provider`: the one it is created on, when it is created now (see _orchestrator_draft).
    """
    existing = orch.store.get_agent(ORCHESTRATOR_ID)
    if existing:
        return existing
    draft = orch._orchestrator_draft(provider)
    agent = orch.store.add_agent(replace(draft, cwd=str(config.workspace_dir())))
    return _noted(agent, draft.provider_note)


def _orchestrator_draft(provider: str | None = None, wait: bool = True) -> Agent:
    """The orchestrator agent as it is created on first use, without creating anything
    (not stored; its workspace is made when it is created). Its provider: `provider`
    (explicit), else the orchestrator role's, else the first usable one. `wait=False`:
    without waiting for an availability check (for a view of it)."""
    role = roles.load(ORCHESTRATOR_ID)
    defaults = [(role.provider, "the orchestrator role's provider")]
    try:
        choice = availability.choose(provider, defaults, wait=wait)
    except availability.NoneUsable as exc:  # its first turn fails with the runner's reason
        choice = availability.Choice(role.provider or next(iter(providers.PROVIDERS)), str(exc))
    except OrchestratorError as exc:  # the role names one not registered in this process
        if provider or not role.provider:
            raise
        choice = availability.Choice(role.provider, str(exc))  # its first turn says so
    return Agent(
        id=ORCHESTRATOR_ID,
        project=None,
        name=ORCHESTRATOR_ID,
        role=ORCHESTRATOR_ID,
        provider=choice.provider,
        cwd="",
        provider_note=choice.note,
    )


def _resolve_after(orch: Facade, after: list[str | int] | None) -> list[int]:
    """Dependencies may name a run id or an agent (meaning its latest run)."""
    run_ids = []
    for ref in after or []:
        if isinstance(ref, int) or str(ref).isdigit():
            if orch.store.get_run(int(ref)) is None:
                raise OrchestratorError(f"unknown run {ref}")
            run_ids.append(int(ref))
        else:
            agent = orch.agent(str(ref))
            timeline = AgentRuns.read(orch.store, agent.id)
            meta = timeline.meta
            # Not a waiting notification: it is deleted when it has nothing to report.
            # Not a compaction either: it is no work of the agent's.
            runs = [
                run
                for run in timeline.answers()
                if not (
                    run.status is RunStatus.WAITING
                    and run.id in meta
                    and meta[run.id].kind == NOTIFICATION
                )
            ]
            if runs:
                run_ids.append(runs[-1].id)
    return run_ids


def withdraw(orch: Facade, run_id: int, sender: Any = ANYONE) -> Run:
    """Withdraw a queued message or compaction that has not started: it never runs and
    leaves no run behind (runs waiting for it are skipped as for any vanished
    dependency); the agent's running turn and its other queued runs go on. `sender`:
    only a run that this agent queued. Returns the run as it was."""
    what = "compaction" if orch.store.meta(run_id).kind == COMPACT else "message"
    try:
        run = orch.store.withdraw_queued(run_id, sender)
    except ValueError as exc:
        raise OrchestratorError(f"cannot withdraw: {exc}") from None
    preview = " ".join(run.prompt.split())[:WITHDRAWN_PREVIEW_CHARS]
    orch.store.add_event(
        run.id, run.agent_id, "info", f"queued {what} {run.id} withdrawn: {preview}"
    )
    # Its runner sees the run gone at its next poll and exits (runner.wait_for_turn);
    # no signal: it may be in the middle of reconcile or a notification launch.
    # Not for the withdrawn run (it is gone), but the agent may now be settled.
    orch.run_ended(run.id, run.agent_id)
    return run


def replace_message(orch: Facade, run_id: int, message: str, sender: Any = ANYONE) -> Run:
    """Replace the text of a queued message that has not started; the agent gets the
    new text when its turn starts. `sender` as in `withdraw`."""
    if not message.strip():
        raise OrchestratorError("the new text is empty (withdraw the message instead)")
    try:
        return orch.store.replace_queued(run_id, message, sender)
    except ValueError as exc:
        raise OrchestratorError(f"cannot edit: {exc}") from None
