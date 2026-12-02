"""What an agent loads besides its role prompt: built-in tools, MCP servers, setting sources.

Without a loadout every agent would inherit the user's whole global Claude Code / Codex
configuration (connectors, plugins, skills, MCP servers), which multiplies the size of
every request. Keys, in a role's frontmatter or a loadout.toml table:

  tools              comma-separated built-in tools (Claude `--tools`); `default` = the CLI's
                     default set, `none` = no built-in tools. MCP tools are not affected.
  mcp                `strict` = only the orchestrator's own server (`--strict-mcp-config`);
                     `inherit` = also user, project, plugin and claude.ai connector servers;
                     `project` = a project-bound role's: `strict` plus the servers of the
                     project's approved profile, written from their pinned entries (Claude;
                     other providers: `strict`, with a note; runner.project_servers);
                     `inherit` is ignored (with a warning) from a project's own files, and
                     `project` counts from them only under an approved profile, see
                     resolve()
  setting_sources    Claude setting sources (`--setting-sources`); `project,local` drops the
                     user level (user plugins, skills, commands, hooks) but keeps the
                     project's CLAUDE.md and .claude/; `user,project,local` = inherit
  slash_commands     `false` disables every skill and slash command (`--disable-slash-commands`)
  codex_user_config  `false` = Codex ignores $CODEX_HOME/config.toml (`--ignore-user-config`)
  opencode_user_config
                     `true` = OpenCode keeps the user's global configuration
                     ($XDG_CONFIG_HOME/opencode: providers and models, plugins, skills, the
                     global AGENTS.md) whatever `setting_sources` says, and its skills stay
                     usable without `slash_commands` or `Skill` in `tools` (not with `none`);
                     `false` = `setting_sources` decides, as for Claude. Only `false` counts from a project's own files (resolve());
                     no effect for Claude or Codex
  memory             `true` = Claude also gets Write and Edit, but only for its own memory
                     directory (~/.claude/projects/<project>/memory/); a hook refuses every
                     other target (memory_guard.py). Only for headless turns whose hooks
                     are proven to run (runner.py); otherwise the turn runs without it.
                     No effect when `tools` already grants a file-writing tool (`default`
                     does), in `spartito chat`, or for Codex. Bash is not confined.
  tool_search        whether Claude loads MCP tools on demand (its tool `ToolSearch`) instead
                     of sending every schema with every request; only a restricted `tools`
                     list needs it (`default` has it, `none` gets it under the same rule):
                     `auto` = add ToolSearch on a turn with a capability that brings MCP
                     tools, keeping the `orch` server's tools loaded upfront; `always` = add
                     it on every turn with MCP tools (the `orch` server's too);
                     `never` = never add it. No effect for Codex.

Resolved per key, first hit wins:
  <project>/.orch/loadout.toml [<role>] -> [default] -> $ORCH_HOME/loadout.toml [<role>]
  -> [default] -> the role's frontmatter -> FALLBACK

Dropping the `user` setting source drops all of ~/.claude/settings.json (env, apiKeyHelper,
model, ...), and `codex_user_config = false` drops model_provider and profiles too; users
who rely on those set `setting_sources = "user,project,local"` / `codex_user_config = true`.
"""

from __future__ import annotations

import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from . import config

if TYPE_CHECKING:
    from .roles import Role

KEYS = (
    "tools",
    "mcp",
    "setting_sources",
    "slash_commands",
    "codex_user_config",
    "opencode_user_config",
    "memory",
    "tool_search",
)
TOOL_SEARCH = ("auto", "always", "never")
SOURCES = ("user", "project", "local")
FILENAME = "loadout.toml"
DEFAULT_TABLE = "default"
# For a role that declares nothing: strip the user's global extras, keep the CLI's tools
# (including Skill, so the project's skills and commands stay usable).
FALLBACK: dict[str, Any] = {
    "tools": "default",
    "mcp": "strict",
    "setting_sources": "project,local",
    "slash_commands": True,
    "codex_user_config": False,
    "opencode_user_config": True,
    "memory": False,
    "tool_search": "auto",
}
# A project-bound role's layer, in place of the frontmatter (roles.load, bindings.py): the
# fallback, its MCP servers the project's approved ones (`mcp = project`).
PROJECT_AGENT: dict[str, Any] = {**FALLBACK, "mcp": "project"}
TOOL_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class LoadoutError(Exception):
    """A loadout value or file that cannot be used; the message names where it came from."""


@dataclass(frozen=True)
class Loadout:
    """The default instance restricts nothing: the CLI loads what it would on its own."""

    tools: tuple[str, ...] | None = None  # None: the CLI's default set
    strict_mcp: bool = False
    setting_sources: tuple[str, ...] | None = None  # None: every source
    slash_commands: bool = True
    codex_user_config: bool = True
    opencode_user_config: bool = True
    memory: bool = False  # Write/Edit confined to the memory directory
    tool_search: str = "auto"  # TOOL_SEARCH; matters only with a restricted `tools`
    # `mcp = project`: strict_mcp, plus the project's approved servers (runner.py)
    project_mcp: bool = False


def _items(value: Any, key: str) -> list[str]:
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    if isinstance(value, list) and all(isinstance(item, str) for item in value):
        return [item.strip() for item in value if item.strip()]
    raise LoadoutError(f"`{key}` must be a comma-separated string or a list of strings")


def _flag(value: Any, key: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise LoadoutError(f"`{key}` must be true or false, not {value!r}")


def _value(key: str, value: Any) -> Any:
    """Validate one value and convert it to the type of the Loadout field."""
    if key == "tools":
        if isinstance(value, str) and value.strip().lower() == "default":
            return None
        if isinstance(value, str) and value.strip().lower() == "none":
            return ()
        names = _items(value, key)
        if not names and isinstance(value, str):
            raise LoadoutError("`tools` is empty; use `none` for no built-in tools")
        bad = [name for name in names if not TOOL_NAME.match(name)]
        if bad:
            raise LoadoutError(f"`tools` has invalid tool names: {', '.join(bad)}")
        return tuple(dict.fromkeys(names))
    if key == "mcp":
        if value not in ("strict", "inherit", "project"):
            raise LoadoutError(f"`mcp` must be `strict`, `inherit` or `project`, not {value!r}")
        return value != "inherit"  # `project`: strict, plus servers (Loadout.project_mcp)
    if key == "setting_sources":
        sources = _items(value, key)
        unknown = [source for source in sources if source not in SOURCES]
        if unknown or not sources:
            raise LoadoutError(
                f"`setting_sources` takes a non-empty list of {', '.join(SOURCES)}, not {value!r}"
            )
        return None if set(sources) == set(SOURCES) else tuple(dict.fromkeys(sources))
    if key == "tool_search":
        if value not in TOOL_SEARCH:
            raise LoadoutError(f"`tool_search` must be `auto`, `always` or `never`, not {value!r}")
        return value
    if key in ("slash_commands", "codex_user_config", "opencode_user_config", "memory"):
        return _flag(value, key)
    raise LoadoutError(f"unknown loadout key `{key}` (use: {', '.join(KEYS)})")


def _check(table: dict[str, Any], where: str) -> dict[str, Any]:
    for key, value in table.items():
        try:
            _value(key, value)
        except LoadoutError as exc:
            raise LoadoutError(f"{where}: {exc}") from None
    return table


def load_file(path: Path) -> dict[str, dict[str, Any]]:
    """Tables of one loadout.toml, every value validated; {} when the file does not exist."""
    if not path.exists():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise LoadoutError(f"{path}: cannot read: {exc}") from None
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise LoadoutError(f"{path}: invalid TOML: {exc}") from None
    for name, table in data.items():
        if not isinstance(table, dict):
            raise LoadoutError(
                f"{path}: `{name}` must be a table ([default] or [<role>]), not a plain value"
            )
        _check(table, f"{path} [{name}]")
    return data


# What a project's own files cannot grant: (key, value as written) -> what it would give.
GRANTS = {
    ("mcp", "inherit"): "more MCP servers",
    ("opencode_user_config", "true"): "the user's global opencode configuration",
    ("mcp", "project"): "the MCP servers of its profile",
}
# Of GRANTS, what a project's own files may ask for once the owner approved its profile
# (the approval is the owner's grant; docs/project-environments-design.md, §7 Loadout), and
# what the value stands for without one. Such a value narrows: refused, it is not skipped
# (a lower layer may be looser, such as a home `mcp = inherit`) but taken as this value.
APPROVED_GRANTS = {("mcp", "project"): "strict"}
SKIP = object()  # _granted: the layer's value does not count, the next layer decides


def _granted(
    key: str,
    value: Any,
    where: str,
    project: bool,
    warn: Callable[[str], None] | None,
    profiled: bool = False,
) -> Any:
    """The value a layer gives for `key`: `value` itself, SKIP for a GRANTS value from a
    project's own file, or for one of APPROVED_GRANTS without an approved profile
    (`profiled`) the narrower value it stands for; a refusal is reported through `warn`."""
    written = str(value).strip().lower() if isinstance(value, bool | str) else None
    grant = GRANTS.get((key, written)) if project else None
    narrowed = APPROVED_GRANTS.get((key, written))
    if grant is None or (profiled and narrowed is not None):
        return value
    if narrowed is not None:
        if warn:
            warn(
                f"{where}: `{key} = {written}` runs as `{key} = {narrowed}`: a project's own"
                f" files give its agents {grant} only under an approved profile, and the"
                f" project has none; approve it with `{config.CLI_NAME} project profile approve`"
            )
        return narrowed
    if warn:
        warn(
            f"{where}: ignoring `{key} = {written}`: a project's own files cannot give its "
            f"agents {grant}; set it in {config.home() / FILENAME}"
        )
    return SKIP


def resolve(
    role: Role,
    project_path: str | Path | None = None,
    warn: Callable[[str], None] | None = None,
    profiled: bool = False,
) -> Loadout:
    """The loadout an agent with this role runs with. Raises LoadoutError.

    Tables naming no known role are ignored (a home-level file may name a role that exists
    only in another project) and reported through `warn`. `profiled`: the project has a
    profile the owner approved (lead_env.applies), under which its own files may ask for
    `mcp = project` (APPROVED_GRANTS).
    """
    from . import roles  # roles imports KEYS from here

    files = []
    if project_path:
        files.append(Path(project_path) / ".orch" / FILENAME)
    files.append(config.home() / FILENAME)
    layers: list[tuple[str, dict[str, Any]]] = []
    known: set[str] | None = None
    for path in files:
        tables = load_file(path)
        if warn and set(tables) - {DEFAULT_TABLE, role.name}:
            if known is None:
                known = {other.name for other in roles.available(project_path)}
            unknown = sorted(set(tables) - {DEFAULT_TABLE} - known)
            if unknown:
                names = ", ".join(f"[{name}]" for name in unknown)
                warn(f"{path}: ignoring {names}: no such role here")
        for name in (role.name, DEFAULT_TABLE):
            layers.append((f"{path} [{name}]", tables.get(name, {})))
    layers.append((f"{role.source} (frontmatter)", role.loadout))
    layers.append(("fallback", FALLBACK))
    # A repository grants nothing: `mcp = inherit` and `opencode_user_config = true` from
    # its own files (the project's loadout.toml, a role file in its .orch/roles/) are
    # skipped as if the key were absent. `mcp = project` from them without an approved
    # profile is `strict` (APPROVED_GRANTS): it narrows, and a lower layer may not.
    project_layers = {0, 1} if project_path else set()
    if project_path and Path(role.source).is_relative_to(Path(project_path) / ".orch"):
        project_layers.add(len(layers) - 2)
    values: dict[str, Any] = {}
    for key in KEYS:
        where, given = next(
            (where, given)
            for index, (where, layer) in enumerate(layers)
            if key in layer
            and (given := _granted(key, layer[key], where, index in project_layers, warn, profiled))
            is not SKIP
        )
        try:
            values[key] = _value(key, given)
        except LoadoutError as exc:
            raise LoadoutError(f"{where}: {exc}") from None
        if key == "mcp":
            values["project_mcp"] = given == "project"
    return Loadout(
        tools=values["tools"],
        strict_mcp=values["mcp"],
        setting_sources=values["setting_sources"],
        slash_commands=values["slash_commands"],
        codex_user_config=values["codex_user_config"],
        opencode_user_config=values["opencode_user_config"],
        memory=values["memory"],
        tool_search=values["tool_search"],
        project_mcp=values["project_mcp"],
    )
