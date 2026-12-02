"""The HTTP client of task-source adapters (`SourceContext.http`; phase 6): GET only, https
only, no redirect to another host, the credential sent only to the host it is bound to.

- Every request's timeout is bounded by the fetch's deadline (and REQUEST_SECONDS); one that
  cannot finish before it fails.
- A response over MAX_BYTES fails (the fetch stores nothing).
- The User-Agent is `spartito`, with nothing about the user or the machine.
- A redirect is followed (at most MAX_REDIRECTS) only to https on the same host; any other is
  refused.
- 401 and 403 raise Refused (the source stops until its credential changes), 429 and 503
  RetryLater with the server's Retry-After, any other non-2xx a SourceError with the status
  only: never a body, a header or the credential.
- A per-host limit (`Spacing`) spaces the requests of every sync process to one host by
  MIN_INTERVAL seconds, through a locked file in the runtime directory.

The standard library only (urllib). Tests replace `transport` (no network) and `Spacing`'s
clock.
"""

from __future__ import annotations

import base64
import email.utils
import fcntl
import hashlib
import json
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urljoin, urlsplit

from .. import config
from .base import SourceError
from .credentials import BASIC, Secret, host_of

USER_AGENT = "spartito"
MAX_BYTES = 8 * 1024 * 1024  # one response
REQUEST_SECONDS = 30.0  # one request at most, within the deadline
MAX_REDIRECTS = 3
MIN_INTERVAL = 0.5  # seconds between two requests to one host, across sync processes
MAX_RETRY_AFTER = 24 * 3600


class Refused(SourceError):
    """401 or 403: the credential was refused."""

    def __init__(self, message: str, status: int) -> None:
        super().__init__(message)
        self.status = status


class RetryLater(SourceError):
    """429 or 503: the server asked to wait `retry_after` seconds (None: it did not say)."""

    def __init__(self, message: str, retry_after: float | None) -> None:
        super().__init__(message)
        self.retry_after = retry_after


@dataclass
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


# (url, headers, timeout) -> Response, without following redirects; raises OSError
Transport = Callable[[str, dict[str, str], float], Response]


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None  # the 3xx comes back as an HTTPError: HttpClient decides


def urllib_transport(url: str, headers: dict[str, str], timeout: float) -> Response:
    """One GET with urllib: no redirects followed, the body read up to MAX_BYTES + 1."""
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with opener.open(request, timeout=timeout) as reply:
            return Response(reply.status, dict(reply.headers.items()), reply.read(MAX_BYTES + 1))
    except urllib.error.HTTPError as reply:
        with reply:
            body = reply.read(MAX_BYTES + 1) if reply.fp is not None else b""
        return Response(reply.code, dict(reply.headers.items()), body)


def retry_after(value: str | None, clock: Callable[[], float] = time.time) -> float | None:
    """Retry-After in seconds (a number or an HTTP date), at most MAX_RETRY_AFTER; None when
    missing or unreadable."""
    if not value:
        return None
    text = value.strip()
    if text.isdigit():
        return float(min(int(text), MAX_RETRY_AFTER))
    try:
        moment = email.utils.parsedate_to_datetime(text)
    except TypeError, ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    seconds = moment.timestamp() - clock()
    return float(min(max(0.0, seconds), MAX_RETRY_AFTER))


@dataclass
class Spacing:
    """The per-host limit: requests to one host at least `interval` seconds apart, across
    processes (a file per host under `directory`, locked while a request waits its turn)."""

    interval: float | None = None  # None: MIN_INTERVAL
    directory: Path | None = None
    clock: Callable[[], float] = time.time
    sleep: Callable[[float], None] = time.sleep

    def path(self, host: str) -> Path:
        directory = self.directory or config.runtime_dir()
        return directory / f"host-{hashlib.sha256(host.encode()).hexdigest()[:16]}.next"

    def wait(self, host: str, deadline: float) -> None:
        """Wait for the host's turn, then take it. Raises SourceError when the turn comes
        after `deadline` (a time.monotonic() value)."""
        fd = os.open(self.path(host), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            try:
                last = float(os.pread(fd, 64, 0).decode().strip() or 0)
            except ValueError:
                last = 0.0
            interval = MIN_INTERVAL if self.interval is None else self.interval
            pause = last + interval - self.clock()
            if pause > 0:
                if time.monotonic() + pause >= deadline:
                    raise SourceError(f"the sync's deadline passed waiting for {host}")
                self.sleep(pause)
            stamp = f"{self.clock():.6f}".encode()
            os.ftruncate(fd, 0)
            os.pwrite(fd, stamp, 0)
        finally:
            os.close(fd)  # releases the lock


@dataclass
class HttpClient:
    """GET JSON from https URLs for one fetch, until `deadline` (time.monotonic())."""

    deadline: float
    secret: Secret | None = None
    transport: Transport | None = None  # None: urllib_transport
    spacing: Spacing = field(default_factory=Spacing)
    requests: int = 0  # made so far (tests, reports)

    def _headers(self, host: str, scheme: str) -> dict[str, str]:
        headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
        secret = self.secret
        if secret is not None and scheme == "https" and host == secret.host:
            if secret.auth == BASIC:
                token = base64.b64encode(secret.value.encode()).decode()
                headers["Authorization"] = f"Basic {token}"
            else:
                headers["Authorization"] = f"Bearer {secret.value}"
        return headers

    def get(self, url: str, params: Mapping[str, Any] | None = None) -> Response:
        """A 2xx response to GET `url` (with `params` as its query). Raises SourceError,
        Refused or RetryLater."""
        if params:
            url = f"{url}{'&' if urlsplit(url).query else '?'}{urlencode(params)}"
        try:
            host = host_of(url)
        except ValueError as exc:
            raise SourceError(str(exc)) from None
        for _ in range(MAX_REDIRECTS + 1):
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise SourceError("the sync's deadline passed")
            self.spacing.wait(host, self.deadline)
            left = self.deadline - time.monotonic()
            if left <= 0:
                raise SourceError("the sync's deadline passed")
            self.requests += 1
            send = self.transport or urllib_transport
            try:
                reply = send(url, self._headers(host, "https"), min(left, REQUEST_SECONDS))
            except TimeoutError:
                raise SourceError(f"{host} did not answer in time") from None
            except OSError as exc:
                why = getattr(exc, "reason", None) or type(exc).__name__
                raise SourceError(f"{host} could not be reached: {why}") from None
            if len(reply.body) > MAX_BYTES:
                raise SourceError(f"a response of {host} is larger than {MAX_BYTES} bytes")
            status = reply.status
            if 300 <= status < 400:
                location = _header(reply.headers, "Location")
                if not location:
                    raise SourceError(f"{host} answered {status} without a Location")
                target = urljoin(url, location)
                try:
                    if host_of(target) != host:
                        raise ValueError("another host")
                except ValueError:
                    raise SourceError(
                        f"{host} redirected to another host or away from https: refused"
                    ) from None
                url = target
                continue
            if status in (401, 403):
                raise Refused(f"{host} refused the credential (HTTP {status})", status)
            if status in (429, 503):
                wait = retry_after(_header(reply.headers, "Retry-After"))
                after = f"; retry after {wait:g} s" if wait is not None else ""
                raise RetryLater(f"{host} asked to wait (HTTP {status}{after})", wait)
            if not 200 <= status < 300:
                raise SourceError(f"{host} answered HTTP {status}")
            return reply
        raise SourceError(f"{host} redirected more than {MAX_REDIRECTS} times")

    def get_json(self, url: str, params: Mapping[str, Any] | None = None) -> Any:
        reply = self.get(url, params)
        try:
            return json.loads(reply.body.decode("utf-8"))
        except UnicodeDecodeError, ValueError:
            raise SourceError(f"{host_of(url)} did not answer JSON") from None


def _header(headers: Mapping[str, str], name: str) -> str | None:
    wanted = name.lower()
    return next((value for key, value in headers.items() if key.lower() == wanted), None)
