"""Project-bound workers: a role slot that an approved project profile maps to the project's
own agent definitions (docs/project-environments-design.md, §5 and §7).

A profile's `[roles.<slot>]` names a definition per provider. What runs is never the file in
a worktree but the **pinned** content of the approval (discovery.pins), stripped to the
ALLOWED keys (`name`, `description`, `model`, `tools`) and the prompt: hooks, MCP servers,
permission modes and every other key are dropped.

- `mapping(project_path, slot)` reads the approval that counts for the project at that path
  (profiles.for_path, cached per process) and gives the slot's definitions per provider and
  its `missing` rule; None when the slot is not mapped (no profile, none approved, a
  `reapprove` state that holds the roles back).
- At an agent's creation (core/dispatch) the mapping becomes the agent's **binding**, stored
  as JSON in `agents.binding`: the definitions and the rule as they were then. A profile
  changed or revoked afterwards changes nothing for the agent; it applies to new agents.
- Each turn `choose` picks the definition for the agent's provider, as that provider can take
  it (`Provider.project_agents`):

  | value      | how                                                                  |
  |------------|----------------------------------------------------------------------|
  | `inline`   | the definition is given inline and selected (Claude: `--agents` JSON  |
  |            | and `--agent`); live checks 1 and 2 of the design hold               |
  | `prompt`   | the definition's prompt becomes the system prompt (Codex:            |
  |            | `developer_instructions`)                                            |
  | `worktree` | inline would lose to a same-named file: the worktree's file is       |
  |            | selected by name, but only when its canonical hash equals the pin    |
  |            | and its frontmatter has only the allowed keys                        |
  | None       | the provider cannot take one (OpenCode until its live checks pass,   |
  |            | a plugin provider): as if it had no definition                       |

  Without a usable definition the `missing` rule decides: `builtin` (the Spartito role, with
  a note), `portable` (another provider's prompt as the system prompt, its tools not
  translated) or `refuse` (the spawn fails, naming the providers that have one).
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import loadout, profiles, roles, settings
from .models import Agent
from .providers import scan
from .roles import Role

ALLOWED = ("name", "description", "model", "tools")
PROVIDER_ORDER = ("claude", "codex", "opencode")
INLINE, PROMPT, WORKTREE, PORTABLE = "inline", "prompt", "worktree", "portable"
BUILTIN, REFUSE = "builtin", "refuse"
INHERIT = "inherit"  # a definition's model meaning the session's own (Claude subagents)


class Refused(Exception):
    """A mapped slot whose `missing` rule is `refuse` and whose provider has no definition."""


@dataclass
class Definition:
    """A pinned agent definition, stripped to the allowed keys and the prompt. `dropped`: the
    keys it had besides (shown, never passed on)."""

    provider: str
    name: str
    prompt: str
    description: str = ""
    model: str | None = None
    tools: list[str] | None = None
    path: str = ""
    sha256: str = ""
    dropped: list[str] = field(default_factory=list)

    def inline(self) -> dict[str, Any]:
        """The definition as Claude's `--agents` takes it: description and prompt, and the
        model and tools when it names them."""
        entry: dict[str, Any] = {"description": self.description or self.name}
        entry["prompt"] = self.prompt
        if self.tools is not None:
            entry["tools"] = self.tools
        if self.model and self.model != INHERIT:
            entry["model"] = self.model  # Claude checks it; `inherit` is its default anyway
        return entry


def _tools(value: Any) -> list[str] | None:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()]
    return None  # another form (OpenCode's map of tools): not translated


def _text(value: Any) -> str:
    return value.strip() if isinstance(value, str) else ""


def definition(provider: str, name: str, pin: dict[str, Any]) -> Definition | None:
    """The definition of a pin (discovery.pins: an entry `agent:<provider>:<name>`), None when
    its content cannot be read. A Markdown file: its frontmatter and its body as the prompt;
    a Codex TOML file: `developer_instructions` as the prompt; an entry of a JSON file
    (opencode.json): its `prompt`."""
    content = pin.get("content")
    path = str(pin.get("path") or "")
    meta: dict[str, Any]
    if isinstance(content, dict):  # an entry of a JSON file
        meta, prompt = dict(content), _text(content.get("prompt"))
        meta.pop("prompt", None)
    elif not isinstance(content, str):
        return None
    elif path.endswith(".toml"):
        data = scan.parse_toml(content)
        if data is None:
            return None
        meta, prompt = dict(data), _text(data.get("developer_instructions"))
        meta.pop("developer_instructions", None)
    else:
        front, body, _ = scan.frontmatter(content)
        if front is not None and "$raw" in front:
            return None  # a frontmatter Spartito cannot read: nothing to strip it to
        meta, prompt = dict(front or {}), body.strip()
    description = meta.get("description")
    model = meta.get("model")
    return Definition(
        provider=provider,
        name=name,
        prompt=prompt,
        description=description.strip() if isinstance(description, str) else "",
        model=model.strip() if isinstance(model, str) and model.strip() else None,
        tools=_tools(meta.get("tools")) if "tools" in meta else None,
        path=path,
        sha256=str(pin.get("sha256") or ""),
        dropped=sorted(key for key in meta if key not in ALLOWED),
    )


# -- the mapping of a slot ------------------------------------------------------------


@dataclass
class Binding:
    """A mapped slot: its definitions per provider (pinned) and its `missing` rule. Stored on
    an agent (agents.binding) when it is created."""

    slot: str
    missing: str = BUILTIN
    definitions: dict[str, Definition] = field(default_factory=dict)
    names: dict[str, str] = field(default_factory=dict)  # provider -> name, pinned or not
    approval: str = ""  # the sha256 of the approval it came from

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, ensure_ascii=False)

    @classmethod
    def from_json(cls, text: str | None) -> Binding | None:
        """The binding stored on an agent; None for NULL (a Spartito role) or unreadable."""
        if not text:
            return None
        try:
            data = json.loads(text)
            definitions = {
                provider: Definition(**entry)
                for provider, entry in (data.get("definitions") or {}).items()
            }
            return cls(
                slot=data["slot"],
                missing=data.get("missing") or BUILTIN,
                definitions=definitions,
                names=dict(data.get("names") or {}),
                approval=data.get("approval") or "",
            )
        except ValueError, TypeError, KeyError, AttributeError:
            return None

    @property
    def description(self) -> str:
        """The first definition's description, in PROVIDER_ORDER."""
        for definition in self._ordered():
            if definition.description:
                return definition.description
        return ""

    def _ordered(self) -> list[Definition]:
        order = {name: n for n, name in enumerate(PROVIDER_ORDER)}
        return [
            self.definitions[name]
            for name in sorted(self.definitions, key=lambda name: (order.get(name, 99), name))
        ]

    def summary(self) -> dict[str, Any]:
        """For replies and listings: the slot, the definition per provider and the rule."""
        return {"slot": self.slot, "definitions": dict(self.names), "missing": self.missing}


def mapping(project_path: str | Path | None, slot: str) -> Binding | None:
    """The slot's mapping under the profile that applies to the project at `project_path`;
    None when it maps nothing (or no project is registered there). Never raises: a profile
    that cannot be read maps nothing, and the Spartito role applies."""
    if not project_path or slot in profiles.UNMAPPABLE:
        return None
    try:
        status = profiles.for_path(project_path)
    except Exception:
        return None
    if status is None or status.approval is None or not status.profile:
        return None
    table = (status.profile.get("roles") or {}).get(slot)
    if not isinstance(table, dict):
        return None
    entries = status.approval.pinned.get("entries") or {}
    names = {
        provider: name
        for provider, name in table.items()
        if provider != "missing" and isinstance(name, str)
    }
    if not names:
        return None
    definitions = {}
    for provider, name in names.items():
        pin = entries.get(f"agent:{provider}:{name}")
        found = definition(provider, name, pin) if isinstance(pin, dict) else None
        if found is not None:
            definitions[provider] = found
    missing = table.get("missing") if table.get("missing") in profiles.MISSING else BUILTIN
    return Binding(slot, missing, definitions, names, status.approval.sha256)


def mapped_slots(project_path: str | Path | None) -> list[str]:
    """The slots the profile that applies maps (for the role listings)."""
    if not project_path:
        return []
    try:
        status = profiles.for_path(project_path)
    except Exception:
        return []
    if status is None or status.approval is None or not status.profile:
        return []
    return sorted(
        slot
        for slot, table in (status.profile.get("roles") or {}).items()
        if isinstance(table, dict) and slot not in profiles.UNMAPPABLE
    )


# -- the definition a turn runs with ------------------------------------------------


@dataclass
class Choice:
    """What a bound agent runs with on its provider: `definition` and `via` (INLINE, PROMPT,
    WORKTREE or PORTABLE); None: the Spartito role (`note` says why)."""

    definition: Definition | None
    via: str | None
    note: str | None = None


def worktree_matches(cwd: str | Path, definition: Definition) -> bool:
    """Whether the worktree's own file of a definition may stand in for the inline one (a
    provider whose inline definition loses to a same-named file): its canonical hash equals
    the pin and its frontmatter has only the allowed keys."""
    text = scan.read_text(Path(cwd), definition.path)
    if text is None:
        return False
    if definition.path.endswith(".toml"):
        form = profiles.canonical_toml(text)
        data = scan.parse_toml(text) or {}
        keys = set(data) - {"developer_instructions"}
    else:
        form = profiles.canonical_markdown(text)
        meta, _, _ = scan.frontmatter(text)
        keys = set(meta or {})
    if form is None or profiles.sha(form) != definition.sha256:
        return False
    return keys <= set(ALLOWED)


def choose(
    binding: Binding, provider: str, takes: str | None, cwd: str | Path | None = None
) -> Choice:
    """The definition a bound agent of `provider` runs with. `takes`: the provider's
    `project_agents`. Raises Refused under the `refuse` rule when there is none."""
    own = binding.definitions.get(provider)
    why = None
    if own is not None and takes in (INLINE, PROMPT):
        return Choice(own, takes)
    if own is not None and takes == WORKTREE:
        if cwd is not None and worktree_matches(cwd, own):
            return Choice(own, WORKTREE)
        why = (
            f"the worktree's {own.path} is not the approved definition or has keys besides"
            f" {', '.join(ALLOWED)}"
        )
    elif own is not None:
        why = f"{provider} cannot run a project agent definition yet (not verified)"
    elif provider in binding.names:
        why = f"{provider}'s definition '{binding.names[provider]}' was not found when approved"
    else:
        why = f"the profile names no {provider} definition"
    if binding.missing == PORTABLE:
        others = [d for d in binding._ordered() if d.provider != provider or takes is None]
        if others:
            other = others[0]
            return Choice(
                other,
                PORTABLE,
                f"role '{binding.slot}': {why}; the prompt of {other.provider}'s"
                f" '{other.name}' is the system prompt (its tools are not translated)",
            )
    if binding.missing == REFUSE:
        having = ", ".join(sorted(binding.definitions)) or "none"
        raise Refused(
            f"role '{binding.slot}' is mapped by the project profile, but {why}"
            f" (missing = refuse); providers with a definition: {having}"
        )
    return Choice(None, None, f"role '{binding.slot}': {why}; the Spartito role applies")


# -- roles ------------------------------------------------------------------------------


def load_role(name: str, project_path: str | Path | None = None, *, mapped: bool = True) -> Role:
    """The role `name` for a new agent: a slot the project's approved profile maps gives a
    mapped role (it wins over `.orch/roles/<name>.md`); else the Spartito role
    (roles.load). `mapped=False`: the Spartito role only. Raises KeyError.

    Here, not in roles.load, because the profile is read through profiles.py, which imports
    the providers, and roles may not (they reach roles through the loadout)."""
    found = mapping(project_path, name) if mapped and project_path else None
    if found is None:
        return roles.load(name, project_path)
    try:
        own = roles.load(name, project_path)
    except KeyError:
        own = None  # a custom slot only the profile defines
    return roles.Role(
        name=name,
        prompt="",
        description=found.description or (own.description if own else ""),
        lead=False,
        worktree=True,
        # Chosen as today: never switched by the mapping (`missing` decides).
        provider=own.provider if own else None,
        loadout=dict(loadout.PROJECT_AGENT),
        source=f"project profile [roles.{name}]",
        output_schema=None,
        binding=found,
    )


def role_for_agent(agent: Agent, project_path: str | Path | None, takes: str | None) -> Role:
    """The role an existing agent's turn runs with: its stored binding (agents.binding) on
    its provider, as that provider takes a definition (`takes`: its `project_agents`), else
    its Spartito role. A profile changed since the agent was created changes neither. Raises
    KeyError, and Refused for a binding without a definition under `missing = refuse`."""
    stored = Binding.from_json(agent.binding)
    if stored is None:
        return roles.load(agent.role, project_path)
    choice = choose(stored, agent.provider, takes, agent.cwd)
    if choice.definition is None:
        role = roles.load(agent.role, project_path)
        role.definition = choice  # its note says why
        return role
    definition = choice.definition
    model, choice = _model(choice)
    return roles.Role(
        name=agent.role,
        # Selected by name (inline, or the worktree's own file): the prompt is the
        # definition's own. Otherwise it is the system prompt.
        prompt="" if choice.via in (INLINE, WORKTREE) else definition.prompt,
        description=definition.description,
        lead=False,
        worktree=True,
        provider=definition.provider,
        model=model,
        loadout=dict(loadout.PROJECT_AGENT),
        source=f"project profile [roles.{stored.slot}]",
        output_schema=None,
        binding=stored,
        definition=choice,
    )


def _model(choice: Choice) -> tuple[str | None, Choice]:
    """The model a definition sets for its turns: only one passed as the system prompt of its
    own provider (Codex's `-m`), and only as settings.check_model accepts it; else None, with
    a note when it is ignored. An inline definition carries its model in `--agents`; the
    worktree's own file and a portable prompt never set one."""
    definition = choice.definition
    if definition is None or choice.via != PROMPT or not definition.model:
        return None, choice
    if definition.model == INHERIT:
        return None, choice
    try:
        return settings.check_model(definition.model), choice
    except ValueError as error:
        note = f"{definition.provider}'s '{definition.name}': its model is ignored ({error})"
        joined = "; ".join(filter(None, (choice.note, note)))
        return None, Choice(definition, choice.via, joined)


def available_roles(project_path: str | Path | None = None) -> list[Role]:
    """The roles an agent can be created with in the project: the Spartito roles, a slot the
    profile maps as its mapped role."""
    names = {role.name for role in roles.available(project_path)}
    names.update(mapped_slots(project_path))
    return [load_role(name, project_path) for name in sorted(names)]
