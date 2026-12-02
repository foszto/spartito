"""The credentials of task sources, behind `spartito source credential set|rm|list`
(sources/credentials.py has the store and the rules; docs/project-environments-design.md §8).

Setting a credential again is the change a source refused by its host waits for: the
decisions those refusals opened are closed with a note, and the sources sync at their next
round.
"""

from __future__ import annotations

import json
from typing import Any, Protocol

from .. import decisions, keychain, sources
from .. import mcp as mcp_servers
from ..errors import OrchestratorError
from ..sources import credentials, mirror
from ..store import Store


class Facade(Protocol):
    store: Store


def kinds() -> list[str]:
    """The source kinds that take a credential."""
    return [
        kind for kind in sources.kinds() if getattr(sources.get(kind), "needs_credential", False)
    ]


def listing(orch: Facade) -> list[dict[str, Any]]:
    """Every credential as lists show it, with the project sources bound to it: never a
    secret."""
    return [
        {**found.shown(), "used_by": credentials.using(orch.store, found.name)}
        for found in credentials.listing(orch.store)
    ]


def _settle_refusals(orch: Facade, name: str, note: str) -> list[int]:
    """Close the open decisions of the sources refused with credential `name`; their ids."""
    closed = []
    for row in mirror.source_rows(orch.store):
        refused = row.get("refused") or {}
        decision_id = refused.get("decision_id")
        if (
            refused.get("credential") == name
            and isinstance(decision_id, int)
            and decisions.supersede(orch.store, decision_id, note)
        ):
            closed.append(decision_id)
    return closed


def put(
    orch: Facade,
    name: str,
    kind: str,
    url: str,
    auth: str = credentials.BEARER,
    secret: str | None = None,
    env: str | None = None,
) -> dict[str, Any]:
    """Store a credential (its secret in the keychain, or with `env` a `${VAR}` reference);
    a refusal waiting for it ends. {credential: as listed, closed: decision ids}."""
    try:
        found = credentials.put(orch.store, name, kind, url, auth, kinds(), secret=secret, env=env)
    except (ValueError, keychain.KeychainError) as exc:
        raise OrchestratorError(str(exc)) from None
    closed = _settle_refusals(orch, found.name, "the credential was set again")
    shown = {**found.shown(), "used_by": credentials.using(orch.store, found.name)}
    return {"credential": shown, "closed": closed, "warnings": _shared_variable(orch, found)}


def _shared_variable(orch: Facade, found: credentials.Credential) -> list[str]:
    """A `${VAR}` credential's variable is taken out of turns' runners (core/launcher.py):
    say so for every MCP server added in Spartito that references it too."""
    if found.storage != credentials.ENV or not found.reference:
        return []
    users = [
        server.name
        for server in mcp_servers.servers(orch.store)
        if found.reference in json.dumps(dict(server.definition))
    ]
    return [
        f"MCP server '{name}' references {found.reference} too: agents' turns no longer get"
        f" that variable, so the server loses it; give the credential a variable of its own"
        for name in users
    ]


def remove(orch: Facade, name: str) -> dict[str, Any]:
    """Delete a credential and its keychain item; the bindings stay, so a source naming it
    fails until one of the name is set again. {credential, note}."""
    try:
        found, note = credentials.remove(orch.store, name)
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from None
    _settle_refusals(orch, found.name, "the credential was removed")
    return {"credential": found.shown(), "note": note}
