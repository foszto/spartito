"""The operating system's keychain, for the secrets of task-source credentials
(sources/credentials.py): on macOS the `security` command (a generic password in the login
keychain), on Linux `secret-tool` (the Secret Service) when it is installed. Nothing else
here knows where a secret lives.

A secret never goes on a command line, where `ps` shows it: `security` gets its command on
stdin (`security -i`), `secret-tool store` reads the secret from stdin. Errors name the tool
and its exit code, never what it was given.

`ORCH_KEYCHAIN=off` turns the keychain off (credentials are then `${VAR}` references only).
Under the test suite the real tools are never run: tests/home_guard.py sets REFUSE_ENV in
the environment every child inherits, and replaces `run_tool` in its own process, and a test
uses a fake (`use`).
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from typing import Protocol

BACKEND_ENV = "ORCH_KEYCHAIN"  # "off": no keychain
REFUSE_ENV = "ORCH_KEYCHAIN_REFUSE"  # set: the real tools are refused (the test suite)
TIMEOUT = 20.0  # seconds a tool gets (it may ask to unlock the keychain)
SECRET_CHARS = 8192


class KeychainError(Exception):
    """The keychain could not do it; the text never holds a secret."""


class Keychain(Protocol):
    name: str  # as `source credential list` shows the storage

    def get(self, service: str, account: str) -> str | None: ...  # None: no such item

    def set(self, service: str, account: str, secret: str) -> None: ...

    def delete(self, service: str, account: str) -> bool: ...  # whether one was there


def run_tool(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
    """Run a keychain tool (the one place that does). Refused when REFUSE_ENV is set."""
    if os.environ.get(REFUSE_ENV):
        raise KeychainError(f"the real keychain is refused here ({REFUSE_ENV} is set)")
    try:
        return subprocess.run(
            args,
            input=stdin,
            capture_output=True,
            text=True,
            timeout=TIMEOUT,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise KeychainError(f"{args[0]} failed: {type(exc).__name__}") from None


def _plain(secret: str) -> str:
    if not secret or len(secret) > SECRET_CHARS:
        raise KeychainError(f"a secret must have 1 to {SECRET_CHARS} characters")
    if any(ord(char) < 32 or ord(char) == 127 for char in secret):
        raise KeychainError("a secret must not hold line breaks or control characters")
    return secret


class MacKeychain:
    """`security`: a generic password, service and account as given."""

    name = "keychain"
    tool = "/usr/bin/security"

    def get(self, service: str, account: str) -> str | None:
        done = run_tool([self.tool, "find-generic-password", "-s", service, "-a", account, "-w"])
        if done.returncode == 44:  # errSecItemNotFound
            return None
        if done.returncode != 0:
            raise KeychainError(f"security find-generic-password: exit code {done.returncode}")
        return done.stdout.rstrip("\n")

    def set(self, service: str, account: str, secret: str) -> None:
        quoted = '"' + _plain(secret).replace("\\", "\\\\").replace('"', '\\"') + '"'
        line = f"add-generic-password -U -s {_word(service)} -a {_word(account)} -w {quoted}\n"
        done = run_tool([self.tool, "-i"], stdin=line)
        if done.returncode != 0:
            raise KeychainError(f"security add-generic-password: exit code {done.returncode}")
        # `security -i` may end with 0 when its command failed: read the item back.
        if self.get(service, account) != secret:
            raise KeychainError("security add-generic-password: the item did not read back")

    def delete(self, service: str, account: str) -> bool:
        done = run_tool([self.tool, "delete-generic-password", "-s", service, "-a", account])
        if done.returncode == 44:
            return False
        if done.returncode != 0:
            raise KeychainError(f"security delete-generic-password: exit code {done.returncode}")
        return True


class SecretTool:
    """`secret-tool` (libsecret): attributes service and account."""

    name = "secret-service"

    def __init__(self, tool: str) -> None:
        self.tool = tool

    def get(self, service: str, account: str) -> str | None:
        done = run_tool([self.tool, "lookup", "service", service, "account", account])
        if done.returncode != 0:
            return None  # secret-tool says "not found" with exit code 1 and no output
        return done.stdout.rstrip("\n") or None

    def set(self, service: str, account: str, secret: str) -> None:
        label = f"{service} {account}"
        args = [self.tool, "store", f"--label={label}", "service", service, "account", account]
        done = run_tool(args, stdin=_plain(secret))
        if done.returncode != 0:
            raise KeychainError(f"secret-tool store: exit code {done.returncode}")

    def delete(self, service: str, account: str) -> bool:
        found = self.get(service, account) is not None
        done = run_tool([self.tool, "clear", "service", service, "account", account])
        if done.returncode != 0 and found:
            raise KeychainError(f"secret-tool clear: exit code {done.returncode}")
        return found


def _word(text: str) -> str:
    """A service or account name for `security -i`: letters, digits and . _ : @ - only."""
    if not text or any(not (char.isalnum() or char in "._:@-") for char in text):
        raise KeychainError(f"not a keychain name: {text!r}")
    return text


_chosen: list[Keychain | None] = []  # use(): the backend in place of the platform's


def use(backend: Keychain | None) -> None:
    """Put `backend` in place of the platform's (None: no keychain); tests."""
    _chosen[:] = [backend]


def reset() -> None:
    _chosen.clear()


def backend() -> Keychain | None:
    """The keychain of this machine, None when there is none (or ORCH_KEYCHAIN=off)."""
    if _chosen:
        return _chosen[0]
    if os.environ.get(BACKEND_ENV, "").strip().lower() == "off":
        return None
    if sys.platform == "darwin" and os.path.exists(MacKeychain.tool):
        return MacKeychain()
    if sys.platform.startswith("linux") and (tool := shutil.which("secret-tool")):
        return SecretTool(tool)
    return None
