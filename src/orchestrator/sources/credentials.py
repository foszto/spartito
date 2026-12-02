"""Host-bound credentials of task sources (docs/project-environments-design.md §8,
"Credentials"; phase 6).

A credential has a name (what a profile's `credential` says), the adapter kind it is for, the
host it may be sent to (an https URL's host) and the way it logs in (`auth`: `bearer`, a
token; `basic`, `user:token`). Its secret is never in the database, a profile, a log, an
error, a sync report or an agent's environment:

- `keychain`: the operating system's keychain (keychain.py), the item `spartito-source:<NAME>`;
- `env`: a `${VAR}` reference, as for MCP servers (mcp.py): the database stores the
  reference, and the value is read from the sync process's environment at fetch time.
  The runners of turns do not get the variable (core/launcher.py).

The table `source_credentials` holds the rest; `credential_bindings` binds a project's source
to a credential, written with the profile's approval (profiles.py) and deleted with the
project, never the credential: it is the user's.

`resolve` is what a fetch uses: the credential named by an approved, bound source, of the
source's kind and host; `Unavailable` when its secret cannot be read in this process (it is
retried with the backoff, never sent as an empty login).
"""

from __future__ import annotations

import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from .. import keychain
from ..store import Store, now
from .base import SourceError

KEYCHAIN, ENV = "keychain", "env"
BEARER, BASIC = "bearer", "basic"
AUTHS = (BEARER, BASIC)
SERVICE = "spartito-source:"  # the keychain item's service: spartito-source:<NAME>
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")  # as profiles.NAME_RE
VARIABLE = re.compile(r"(?:\$\{)?([A-Za-z_][A-Za-z0-9_]*)\}?\Z")
REFERENCE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}\Z")


class Unavailable(SourceError):
    """The credential cannot be used in this process (missing, not set, of another kind or
    host): reported and retried with the backoff."""


@dataclass(frozen=True)
class Credential:
    name: str
    kind: str
    host: str
    storage: str  # KEYCHAIN or ENV
    auth: str  # BEARER or BASIC
    reference: str | None = None  # ${VAR} for ENV
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Credential:
        names = cls.__dataclass_fields__
        return cls(**{key: value for key, value in dict(row).items() if key in names})

    def shown(self) -> dict[str, Any]:
        """What lists show: never the value."""
        return {
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "auth": self.auth,
            "storage": self.reference if self.storage == ENV else KEYCHAIN,
            "updated_at": self.updated_at,
        }

    @property
    def stamp(self) -> str:
        """Changes whenever the credential is set again (a refusal waits for it)."""
        return f"{self.name}@{self.updated_at}"


@dataclass(frozen=True)
class Secret:
    """A resolved credential for one fetch: its secret, how it logs in, the host it may be
    sent to. Its repr never shows the secret."""

    name: str
    host: str
    auth: str
    value: str
    stamp: str

    def __repr__(self) -> str:
        return f"Secret({self.name!r}, host={self.host!r}, auth={self.auth!r})"

    __str__ = __repr__


def host_of(url: Any) -> str:
    """The host an https URL names (lower case, with a port when it has one). Raises
    ValueError for anything but https, a URL with a login in it or without a host."""
    if not isinstance(url, str):
        raise ValueError("the URL must be a string")
    parts = urlsplit(url.strip())
    if parts.scheme.lower() != "https":
        raise ValueError(f"only https URLs: {url!r}")
    if parts.username is not None or parts.password is not None:
        raise ValueError("the URL must not hold a login: give the secret on stdin")
    try:
        host, port = parts.hostname, parts.port
    except ValueError:
        raise ValueError(f"not a valid URL: {url!r}") from None
    if not host:
        raise ValueError(f"the URL has no host: {url!r}")
    return f"{host.lower()}:{port}" if port and port != 443 else host.lower()


def check_name(name: Any) -> str:
    if not isinstance(name, str) or not NAME.match(name):
        raise ValueError(
            f"invalid credential name {name!r}: letters, digits, '.', '-' and '_',"
            " at most 64 characters"
        )
    return name


def check_kind(kind: Any, kinds: list[str]) -> str:
    if kind not in kinds:
        raise ValueError(f"unknown credential kind {kind!r} (kinds: {', '.join(kinds) or 'none'})")
    return kind


def check_secret(secret: Any, auth: str) -> str:
    """A secret as given on stdin: one line, not empty; for `basic`, `user:token`."""
    if not isinstance(secret, str):
        raise ValueError("the secret must be text")
    secret = secret.strip("\r\n")
    if not secret.strip():
        raise ValueError("the secret is empty")
    if any(ord(char) < 32 or ord(char) == 127 for char in secret):
        raise ValueError("the secret must be one line without control characters")
    if len(secret) > keychain.SECRET_CHARS:
        raise ValueError(f"the secret is too long (at most {keychain.SECRET_CHARS} characters)")
    if auth == BASIC and ":" not in secret[1:-1]:
        raise ValueError("a basic credential is `user:token`")
    return secret


def variable(value: Any) -> str:
    """`VAR` or `${VAR}` as the reference `${VAR}`. Raises ValueError."""
    match = VARIABLE.match(value) if isinstance(value, str) else None
    if not match or (value.startswith("${") != value.endswith("}")):
        raise ValueError(f"not an environment variable's name: {value!r}")
    return "${" + match[1] + "}"


def service(name: str) -> str:
    return SERVICE + name


# -- the table ----------------------------------------------------------------------------


def get(store: Store, name: str) -> Credential | None:
    with store.connection() as conn:
        row = conn.execute("SELECT * FROM source_credentials WHERE name = ?", (name,)).fetchone()
    return Credential.from_row(row) if row else None


def listing(store: Store) -> list[Credential]:
    with store.connection() as conn:
        rows = conn.execute("SELECT * FROM source_credentials ORDER BY name").fetchall()
    return [Credential.from_row(row) for row in rows]


def put(
    store: Store,
    name: str,
    kind: str,
    url: str,
    auth: str,
    kinds: list[str],
    secret: str | None = None,
    env: str | None = None,
    vault: keychain.Keychain | None = None,
) -> Credential:
    """Store a credential, replacing one of the name: its secret in the keychain (`vault`,
    keychain.backend() by default), or with `env` only the `${VAR}` reference. Raises
    ValueError (what to change) or keychain.KeychainError."""
    check_name(name)
    check_kind(kind, kinds)
    host = host_of(url)
    if auth not in AUTHS:
        raise ValueError(f"auth must be one of: {', '.join(AUTHS)}")
    before = get(store, name)
    if env is not None:
        if secret is not None:
            raise ValueError("give either the secret or --env, not both")
        storage, reference = ENV, variable(env)
    else:
        vault = vault if vault is not None else keychain.backend()
        if vault is None:
            raise ValueError(
                "there is no keychain here: put the secret in an environment variable of the"
                " service and give --env VAR"
            )
        storage, reference = KEYCHAIN, None
        vault.set(service(name), host, check_secret(secret, auth))
    stamp = datetime.now(UTC).isoformat()  # to the microsecond: `Credential.stamp`
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO source_credentials (name, kind, host, storage, auth, reference,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(name) DO UPDATE SET kind = excluded.kind, host = excluded.host,"
            " storage = excluded.storage, auth = excluded.auth,"
            " reference = excluded.reference, updated_at = excluded.updated_at",
            (name, kind, host, storage, auth, reference, stamp, stamp),
        )
    if (  # the old keychain item is not used any more
        before is not None
        and before.storage == KEYCHAIN
        and (storage != KEYCHAIN or before.host != host)
    ):
        _forget(before, vault)
    found = get(store, name)
    assert found is not None
    return found


def _forget(credential: Credential, vault: keychain.Keychain | None = None) -> bool:
    vault = vault if vault is not None else keychain.backend()
    if vault is None:
        return False
    return vault.delete(service(credential.name), credential.host)


def remove(
    store: Store, name: str, vault: keychain.Keychain | None = None
) -> tuple[Credential, str | None]:
    """Delete a credential and its keychain item: (it, a note when the item could not be
    deleted). Its bindings stay (a profile still names it; its source then fails until a
    credential of the name is set again). Raises ValueError for an unknown name."""
    found = get(store, name)
    if found is None:
        raise ValueError(f"there is no credential {name!r}")
    with store.transaction() as conn:
        conn.execute("DELETE FROM source_credentials WHERE name = ?", (name,))
    note = None
    if found.storage == KEYCHAIN:
        try:
            _forget(found, vault)
        except keychain.KeychainError as exc:
            note = f"its keychain item was not deleted: {exc}"
    return found, note


def env_names(store: Store) -> list[str]:
    """The environment variables `${VAR}` credentials name (kept out of turns' runners)."""
    try:
        with store.connection() as conn:
            rows = conn.execute(
                "SELECT reference FROM source_credentials WHERE storage = ?", (ENV,)
            ).fetchall()
    except sqlite3.OperationalError:  # a database from before the table: none
        return []
    return [m[1] for row in rows if (m := REFERENCE.match(row["reference"] or ""))]


def resolve(
    store: Store, name: str, kind: str, url: str, vault: keychain.Keychain | None = None
) -> Secret:
    """The secret of credential `name` for a source of `kind` at `url`, read now. Raises
    Unavailable: no such credential, of another kind or host, or its secret is not
    available in this process (an unset or empty variable, no keychain item)."""
    found = get(store, name)
    if found is None:
        raise Unavailable(f"credential {name!r} is not set (`source credential set {name}`)")
    try:
        host = host_of(url)
    except ValueError as exc:
        raise Unavailable(f"credential {name!r}: {exc}") from None
    if found.kind != kind:
        raise Unavailable(f"credential {name!r} is for {found.kind}, not {kind}")
    if found.host != host:
        raise Unavailable(f"credential {name!r} is bound to {found.host}, not {host}")
    if found.storage == ENV:
        match = REFERENCE.match(found.reference or "")
        value = os.environ.get(match[1], "") if match else ""
        if not value.strip():
            raise Unavailable(
                f"credential {name!r}: {found.reference} is not set in this process"
                " (the dashboard server's or the service's environment)"
            )
    else:
        vault = vault if vault is not None else keychain.backend()
        if vault is None:
            raise Unavailable(f"credential {name!r}: there is no keychain in this process")
        try:
            value = vault.get(service(name), found.host) or ""
        except keychain.KeychainError as exc:
            raise Unavailable(f"credential {name!r}: {exc}") from None
        if not value.strip():
            raise Unavailable(f"credential {name!r} has no keychain item in this process")
    return Secret(name, found.host, found.auth, value.strip("\r\n"), found.stamp)


# -- bindings: a project's source to a credential, with the approval ------------------------


def sources_with_credentials(data: dict[str, Any]) -> list[dict[str, Any]]:
    """The sources of a profile that name a credential: {source, credential, kind, host}
    (host "" when the source has no https url)."""
    found = []
    for source in data.get("sources") or []:
        if not isinstance(source, dict) or not isinstance(source.get("credential"), str):
            continue
        try:
            host = host_of(source.get("url"))
        except ValueError:
            host = ""
        found.append(
            {
                "source": str(source.get("name")),
                "credential": source["credential"],
                "kind": str(source.get("kind")),
                "host": host,
            }
        )
    return found


def bind(conn: sqlite3.Connection, project: str, approval_id: int, data: dict[str, Any]) -> None:
    """In the approval's transaction: the project's bindings are the approved profile's."""
    conn.execute("DELETE FROM credential_bindings WHERE project = ?", (project,))
    stamp = now()
    for item in sources_with_credentials(data):
        conn.execute(
            "INSERT INTO credential_bindings (project, source, credential, kind, host,"
            " approval_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                project,
                item["source"],
                item["credential"],
                item["kind"],
                item["host"],
                approval_id,
                stamp,
            ),
        )


def bindings(store: Store, project: str | None = None) -> list[dict[str, Any]]:
    query, args = "SELECT * FROM credential_bindings", ()
    if project is not None:
        query, args = query + " WHERE project = ?", (project,)
    with store.connection() as conn:
        rows = conn.execute(query + " ORDER BY project, source", args).fetchall()
    return [dict(row) for row in rows]


def unbound(store: Store, project: str, approval_id: int, data: dict[str, Any]) -> list[int]:
    """The indexes of the profile's sources whose credential the approval `approval_id` did
    not bind as they are now (an approval from before credentials were bound)."""
    rows = {
        row["source"]: row for row in bindings(store, project) if row["approval_id"] == approval_id
    }
    missing = []
    for n, source in enumerate(data.get("sources") or []):
        if not isinstance(source, dict) or not isinstance(source.get("credential"), str):
            continue
        row = rows.get(str(source.get("name")))
        try:
            host = host_of(source.get("url"))
        except ValueError:
            host = ""
        if row is None or (row["credential"], row["kind"], row["host"]) != (
            source["credential"],
            str(source.get("kind")),
            host,
        ):
            missing.append(n)
    return missing


def delete_project(conn: sqlite3.Connection, project: str) -> int:
    """The project's bindings (removed, or registered again); the credentials stay."""
    return conn.execute("DELETE FROM credential_bindings WHERE project = ?", (project,)).rowcount


def using(store: Store, name: str) -> list[str]:
    """`project/source` of every binding to the credential."""
    return [
        f"{row['project']}/{row['source']}" for row in bindings(store) if row["credential"] == name
    ]
