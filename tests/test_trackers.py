"""Task sources, phase 6: issue trackers and their credentials. The keychain (a fake: the
real one is refused under the suite), the host-bound credential store and `source
credential`, the https-only HTTP client with the per-host limit, a tracker adapter registered
as a plugin is (faketracker.py, against a fake transport: no network), missing versus refused
credentials, Retry-After, shared fetches within a round, bindings with the approval and older
approvals."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import faketracker
import pytest
from test_discovery import put
from test_notifications import lead
from typer.testing import CliRunner

from orchestrator import cli, decisions, keychain, profiles, sources
from orchestrator.core import launcher, task_sync
from orchestrator.models import Run
from orchestrator.service import Orchestrator, OrchestratorError
from orchestrator.sources import ExternalTask, SourceContext, SourceError, credentials, mirror
from orchestrator.sources import http as source_http
from orchestrator.sources.http import HttpClient, Refused, Response, RetryLater, Spacing

KIND = faketracker.KIND
SITE = "https://tracker.example.com"
TOKEN = "s3cr3t-token-value"

PROFILE = f"""\
version = 1

[[sources]]
name = "tracker"
kind = "{KIND}"
url = "{SITE}"
credential = "tracker-main"
poll = "10m"
[sources.select]
query = "project:PROJ open"
[sources.status_map]
"To Do" = "ready"
"In Progress" = "in_progress"
"Done" = "done"

[board.states]
ready = ["tracker"]
in_progress = ["tracker"]
done = ["tracker"]
"""


class FakeKeychain:
    name = "keychain"

    def __init__(self) -> None:
        self.items: dict[tuple[str, str], str] = {}

    def get(self, service: str, account: str) -> str | None:
        return self.items.get((service, account))

    def set(self, service: str, account: str, secret: str) -> None:
        self.items[(service, account)] = secret

    def delete(self, service: str, account: str) -> bool:
        return self.items.pop((service, account), None) is not None


@pytest.fixture
def vault() -> Iterator[FakeKeychain]:
    fake = FakeKeychain()
    keychain.use(fake)
    yield fake
    keychain.reset()


def issue(key: str, title: str, status: str, description: str = "") -> dict[str, Any]:
    return {
        "id": key,
        "title": title,
        "status": status,
        "description": description,
        "url": f"{SITE}/issues/{key}",
    }


class Tracker:
    """A fake transport standing in for the example tracker: `GET /issues` answers the issues,
    other paths 404; answers queued first. Records every request."""

    def __init__(self, issues: list[dict[str, Any]] | None = None) -> None:
        self.issues = (
            issues
            if issues is not None
            else [
                issue("PROJ-1", "Login reset", "In Progress", "Reset by mail.\n- one\n- two"),
                issue("PROJ-2", "Search", "To Do", "plain text"),
                issue("PROJ-3", "Old thing", "Done"),
            ]
        )
        self.calls: list[tuple[str, dict[str, str], float]] = []
        self.queued: list[Response] = []

    def __call__(self, url: str, headers: dict[str, str], timeout: float) -> Response:
        self.calls.append((url, headers, timeout))
        if self.queued:
            return self.queued.pop(0)
        from urllib.parse import urlsplit

        if not urlsplit(url).path.endswith("/issues"):
            return Response(404, {}, b"{}")
        body = json.dumps({"issues": self.issues}).encode()
        return Response(200, {"Content-Type": "application/json"}, body)


@pytest.fixture
def tracker(monkeypatch: pytest.MonkeyPatch) -> Tracker:
    """Every HttpClient of this process talks to the fake; the per-host limit is off."""
    fake = Tracker()
    monkeypatch.setattr(source_http, "urllib_transport", fake)
    monkeypatch.setattr(source_http, "MIN_INTERVAL", 0.0)
    return fake


def client(
    transport: Any, secret: credentials.Secret | None = None, seconds: float = 30
) -> HttpClient:
    return HttpClient(time.monotonic() + seconds, secret, transport, Spacing(interval=0))


def secret(auth: str = "bearer", host: str = "tracker.example.com") -> credentials.Secret:
    return credentials.Secret("tracker-main", host, auth, TOKEN, "tracker-main@1")


def tracked(orch: Orchestrator, repo: Path, project: str, text: str = PROFILE) -> None:
    put(repo, ".orch/project.toml", text)
    orch.approve_profile(project)


def sync(orch: Orchestrator, project: str, tick: str | None = None) -> dict[str, Any]:
    return task_sync.sync_project(orch.store, project, time.monotonic() + 30, True, tick)


def source_row(orch: Orchestrator, project: str) -> dict[str, Any]:
    return next(r for r in mirror.source_rows(orch.store, project) if r["source"] == "tracker")


def env_credential(
    orch: Orchestrator, monkeypatch: pytest.MonkeyPatch, auth: str = "bearer"
) -> None:
    secret_value = TOKEN if auth == "bearer" else f"someone@example.com:{TOKEN}"
    monkeypatch.setenv("TRACKER_TOKEN", secret_value)
    orch.set_source_credential("tracker-main", KIND, SITE, auth, env="TRACKER_TOKEN")


def other_repo(tmp_path: Path, name: str) -> Path:
    path = tmp_path / name
    path.mkdir()
    subprocess.run(["git", "init", "-q", "-b", "main", str(path)], check=True)
    subprocess.run(
        ["git", "-C", str(path), "-c", "user.name=t", "-c", "user.email=t@example.com",
         "commit", "-q", "--allow-empty", "-m", "init"],
        check=True,
    )  # fmt: skip
    return path


# -- the keychain and its guard --------------------------------------------------------


def test_the_real_keychain_is_refused_under_the_suite() -> None:
    assert os.environ[keychain.REFUSE_ENV] and os.environ[keychain.BACKEND_ENV] == "off"
    assert keychain.backend() is None
    with pytest.raises(RuntimeError, match="real keychain is refused"):
        keychain.MacKeychain().get("spartito-source:x", "tracker.example.com")
    with pytest.raises(RuntimeError, match="real keychain is refused"):
        keychain.run_tool(["/usr/bin/security", "list-keychains"])
    # A child inherits the refusal: the real tool is never started there either.
    code = (
        "from orchestrator import keychain\n"
        "try:\n    keychain.run_tool(['/usr/bin/false'])\n"
        "except keychain.KeychainError as e:\n    print('refused:', e)\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert done.stdout.startswith("refused:")


def test_the_macos_backend_keeps_the_secret_off_the_command_line(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[list[str], str | None]] = []
    stored: dict[str, str] = {}

    def run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        calls.append((args, stdin))
        if args[1] == "-i":
            stored["line"] = stdin or ""
            return subprocess.CompletedProcess(args, 0, "", "")
        if args[1] == "find-generic-password":
            return subprocess.CompletedProcess(args, 0, 'a"b\\c\n', "")
        return subprocess.CompletedProcess(args, 44, "", "")

    monkeypatch.setattr(keychain, "run_tool", run)
    mac = keychain.MacKeychain()
    mac.set("spartito-source:tracker-main", "tracker.example.com", 'a"b\\c')
    assert all('a"b' not in " ".join(args) for args, _ in calls)
    assert stored["line"] == (
        "add-generic-password -U -s spartito-source:tracker-main -a tracker.example.com"
        ' -w "a\\"b\\\\c"\n'
    )
    assert mac.delete("spartito-source:gone", "tracker.example.com") is False
    with pytest.raises(keychain.KeychainError, match="line breaks"):
        mac.set("spartito-source:x", "tracker.example.com", "two\nlines")


def test_secret_tool_reads_the_secret_from_stdin(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], str | None]] = []

    def run(args: list[str], stdin: str | None = None) -> subprocess.CompletedProcess[str]:
        calls.append((args, stdin))
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(keychain, "run_tool", run)
    keychain.SecretTool("/usr/bin/secret-tool").set("spartito-source:t", "h.example.com", TOKEN)
    args, stdin = calls[0]
    assert stdin == TOKEN and TOKEN not in " ".join(args)


# -- the credential store ------------------------------------------------------------------


def test_host_of_takes_https_only() -> None:
    assert credentials.host_of("https://Tracker.Example.com/tracker/") == "tracker.example.com"
    assert credentials.host_of("https://tracker.example.com:8443") == "tracker.example.com:8443"
    for bad in ("http://tracker.example.com", "ftp://x", "https://", "https://u:p@x.example.com"):
        with pytest.raises(ValueError):
            credentials.host_of(bad)


def test_a_credential_in_the_keychain_never_reaches_the_database(
    orch: Orchestrator, vault: FakeKeychain
) -> None:
    done = orch.set_source_credential(
        "tracker-main", KIND, SITE + "/", "bearer", secret=TOKEN + "\n"
    )
    assert done["credential"] == {
        "name": "tracker-main",
        "kind": KIND,
        "host": "tracker.example.com",
        "auth": "bearer",
        "storage": "keychain",
        "updated_at": done["credential"]["updated_at"],
        "used_by": [],
    }
    assert vault.items == {("spartito-source:tracker-main", "tracker.example.com"): TOKEN}
    for path in orch.store.path.parent.glob("orch.db*"):
        assert TOKEN.encode() not in path.read_bytes()
    found = credentials.resolve(orch.store, "tracker-main", KIND, SITE)
    assert found.value == TOKEN and TOKEN not in repr(found) and TOKEN not in str(found)

    orch.set_source_credential(  # another host: the old item goes
        "tracker-main", KIND, "https://other.example.com", "bearer", secret="x"
    )
    assert list(vault.items) == [("spartito-source:tracker-main", "other.example.com")]
    orch.remove_source_credential("tracker-main")
    assert vault.items == {} and orch.source_credentials() == []


def test_a_credential_is_refused_without_a_keychain_or_with_a_wrong_kind(
    orch: Orchestrator,
) -> None:
    with pytest.raises(OrchestratorError, match="there is no keychain here: .* --env VAR"):
        orch.set_source_credential("t", KIND, SITE, secret=TOKEN)
    with pytest.raises(OrchestratorError, match="unknown credential kind 'markdown-table'"):
        orch.set_source_credential("t", "markdown-table", SITE, env="X")
    with pytest.raises(OrchestratorError, match="only https"):
        orch.set_source_credential("t", KIND, "http://tracker.example.com", env="X")
    with pytest.raises(OrchestratorError, match="auth must be one of"):
        orch.set_source_credential("t", KIND, SITE, "digest", env="X")
    with pytest.raises(OrchestratorError, match="not an environment variable"):
        orch.set_source_credential("t", KIND, SITE, env="${A:-b}")
    with pytest.raises(OrchestratorError, match="invalid credential name"):
        orch.set_source_credential("../t", KIND, SITE, env="X")
    assert orch.source_credentials() == []


def test_a_basic_secret_is_user_and_token(orch: Orchestrator, vault: FakeKeychain) -> None:
    with pytest.raises(OrchestratorError, match="user:token"):
        orch.set_source_credential("t", KIND, SITE, "basic", secret=TOKEN)
    with pytest.raises(OrchestratorError, match="empty"):
        orch.set_source_credential("t", KIND, SITE, secret="\n")
    orch.set_source_credential("t", KIND, SITE, "basic", secret="a@b.example:tok")


def test_an_env_credential_is_read_at_fetch_time_and_never_sent_empty(
    orch: Orchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch.set_source_credential("t", KIND, SITE, env="${TRACKER_TOKEN}")
    assert orch.source_credentials()[0]["storage"] == "${TRACKER_TOKEN}"
    monkeypatch.delenv("TRACKER_TOKEN", raising=False)
    with pytest.raises(credentials.Unavailable, match=r"\$\{TRACKER_TOKEN\} is not set"):
        credentials.resolve(orch.store, "t", KIND, SITE)
    monkeypatch.setenv("TRACKER_TOKEN", "  ")
    with pytest.raises(credentials.Unavailable, match="is not set"):
        credentials.resolve(orch.store, "t", KIND, SITE)
    monkeypatch.setenv("TRACKER_TOKEN", TOKEN)
    assert credentials.resolve(orch.store, "t", KIND, SITE).value == TOKEN
    with pytest.raises(credentials.Unavailable, match="bound to tracker.example.com, not"):
        credentials.resolve(orch.store, "t", KIND, "https://evil.example.com")
    with pytest.raises(credentials.Unavailable, match=f"is for {KIND}, not"):
        credentials.resolve(orch.store, "t", "issue-tracker:other", SITE)
    with pytest.raises(credentials.Unavailable, match="'nope' is not set"):
        credentials.resolve(orch.store, "nope", KIND, SITE)


def test_turn_runners_do_not_get_a_credentials_variable(
    orch: Orchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch.set_source_credential("t", KIND, SITE, env="TRACKER_TOKEN")
    monkeypatch.setenv("TRACKER_TOKEN", TOKEN)
    monkeypatch.setenv("OTHER_VAR", "kept")
    seen: dict[str, Any] = {}

    class Proc:
        pid = 1

        def wait(self) -> None:
            return None

    def popen(args: list[str], **kwargs: Any) -> Proc:
        seen.update(kwargs["env"])
        return Proc()

    monkeypatch.setattr(launcher.subprocess, "Popen", popen)
    monkeypatch.setattr(orch.store, "update_run", lambda *a, **k: None)
    launcher.launch(orch.store, Run(id=1, agent_id="x", prompt="p"))  # type: ignore[call-arg]
    assert "TRACKER_TOKEN" not in seen and seen["OTHER_VAR"] == "kept"


# -- the command ---------------------------------------------------------------------------


def test_credential_set_reads_the_secret_from_stdin_and_list_never_shows_it(
    orch: Orchestrator, vault: FakeKeychain
) -> None:
    runner = CliRunner()
    args = ["source", "credential", "set", "tracker-main", "--kind", KIND]
    done = runner.invoke(cli.app, [*args, "--url", SITE], input=TOKEN + "\n")
    assert done.exit_code == 0, done.output
    assert TOKEN not in done.output
    assert f"set tracker-main ({KIND}, tracker.example.com, bearer): keychain" in done.output
    assert vault.items[("spartito-source:tracker-main", "tracker.example.com")] == TOKEN

    listed = runner.invoke(cli.app, ["source", "credential", "list"])
    assert "tracker-main" in listed.output and "tracker.example.com" in listed.output
    assert TOKEN not in listed.output
    as_json = runner.invoke(cli.app, ["source", "credential", "list", "--json"])
    assert TOKEN not in as_json.output and json.loads(as_json.output)[0]["storage"] == "keychain"

    assert runner.invoke(cli.app, [*args, "--url", SITE, "--secret", TOKEN]).exit_code != 0
    gone = runner.invoke(cli.app, ["source", "credential", "rm", "tracker-main"])
    assert gone.exit_code == 0 and vault.items == {}
    assert runner.invoke(cli.app, ["source", "credential", "rm", "tracker-main"]).exit_code == 1


def test_credential_commands_are_the_owners(
    orch: Orchestrator, project: str, vault: FakeKeychain, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = CliRunner()
    args = ["source", "credential", "set", "t", "--kind", KIND, "--url", SITE]
    monkeypatch.setenv(cli.CHAT_ENV, "1")
    done = runner.invoke(cli.app, args, input=TOKEN)
    assert done.exit_code == 1 and "refused in a `spartito chat` session" in done.output
    monkeypatch.delenv(cli.CHAT_ENV)
    monkeypatch.setenv("ORCH_AGENT_ID", lead(orch, project))
    done = runner.invoke(cli.app, args, input=TOKEN)
    assert done.exit_code == 1 and "refused in an agent's turn" in done.output
    assert vault.items == {}


# -- the HTTP client -------------------------------------------------------------------------


def ok(body: Any = None, headers: dict[str, str] | None = None) -> Response:
    return Response(200, headers or {}, json.dumps(body if body is not None else {}).encode())


def test_the_client_sends_the_credential_only_to_its_host_over_https() -> None:
    fake = Tracker()
    fake.queued = [ok({"a": 1})]
    got = client(fake, secret()).get_json(SITE + "/x", {"q": "a b"})
    assert got == {"a": 1}
    url, headers, timeout = fake.calls[0]
    assert url == SITE + "/x?q=a+b"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    assert headers["User-Agent"] == "spartito" and 0 < timeout <= source_http.REQUEST_SECONDS

    fake.queued = [ok()]  # another host: no credential
    client(fake, secret()).get("https://other.example.com/x")
    assert "Authorization" not in fake.calls[-1][1]
    with pytest.raises(SourceError, match="only https"):
        client(fake, secret()).get("http://tracker.example.com/x")
    assert len(fake.calls) == 2

    fake.queued = [ok()]
    client(fake, secret("basic")).get(SITE)
    assert fake.calls[-1][1]["Authorization"].startswith("Basic ")


def test_the_client_refuses_a_redirect_to_another_host_or_to_http() -> None:
    fake = Tracker()
    fake.queued = [Response(302, {"Location": "/moved"}, b""), ok({"moved": True})]
    assert client(fake, secret()).get_json(SITE + "/x") == {"moved": True}  # same host
    assert fake.calls[-1][0] == SITE + "/moved" and "Authorization" in fake.calls[-1][1]
    for target in ("https://evil.example.com/x", "http://tracker.example.com/x"):
        fake.queued = [Response(301, {"Location": target}, b"")]
        before = len(fake.calls)
        with pytest.raises(SourceError, match="redirected to another host .*: refused"):
            client(fake, secret()).get(SITE + "/x")
        assert len(fake.calls) == before + 1  # never followed


def test_the_client_caps_responses_and_bounds_requests_by_the_deadline() -> None:
    fake = Tracker()
    fake.queued = [Response(200, {}, b"x" * (source_http.MAX_BYTES + 1))]
    with pytest.raises(SourceError, match="larger than"):
        client(fake).get(SITE)
    fake.queued = [ok()]
    client(fake, seconds=2).get(SITE)
    assert fake.calls[-1][2] <= 2
    with pytest.raises(SourceError, match="deadline passed"):
        client(fake, seconds=-1).get(SITE)

    def slow(url: str, headers: dict[str, str], timeout: float) -> Response:
        raise TimeoutError("timed out")

    with pytest.raises(SourceError, match="did not answer in time"):
        client(slow).get(SITE)


def test_the_client_tells_refusals_and_waits_apart() -> None:
    fake = Tracker()
    for status in (401, 403):
        fake.queued = [Response(status, {}, b'{"token": "echoed"}')]
        with pytest.raises(Refused) as caught:
            client(fake, secret()).get(SITE)
        assert caught.value.status == status and "echoed" not in str(caught.value)
    fake.queued = [Response(429, {"Retry-After": "120"}, b"")]
    with pytest.raises(RetryLater) as later:
        client(fake).get(SITE)
    assert later.value.retry_after == 120
    fake.queued = [Response(503, {}, b"")]
    with pytest.raises(RetryLater) as later:
        client(fake).get(SITE)
    assert later.value.retry_after is None
    fake.queued = [Response(500, {}, b"secret stack")]
    with pytest.raises(SourceError, match=r"answered HTTP 500\Z"):
        client(fake).get(SITE)
    assert source_http.retry_after("Wed, 21 Oct 2015 07:28:00 GMT") == 0
    assert source_http.retry_after(str(10**9)) == source_http.MAX_RETRY_AFTER
    assert source_http.retry_after("soon") is None


def test_the_per_host_limit_spaces_requests_across_clients(tmp_path: Path) -> None:
    clock = [1000.0]
    slept: list[float] = []

    def sleep(seconds: float) -> None:
        slept.append(round(seconds, 3))
        clock[0] += seconds

    spacing = Spacing(interval=2.0, directory=tmp_path, clock=lambda: clock[0], sleep=sleep)
    deadline = time.monotonic() + 30
    spacing.wait("tracker.example.com", deadline)
    spacing.wait("other.example.com", deadline)  # another host: no wait
    clock[0] += 0.5
    Spacing(2.0, tmp_path, lambda: clock[0], sleep).wait("tracker.example.com", deadline)
    assert slept == [1.5]
    with pytest.raises(SourceError, match="deadline passed waiting"):
        spacing.wait("tracker.example.com", time.monotonic() + 0.5)


# -- a tracker adapter as a plugin -------------------------------------------------------


def ctx(transport: Any, auth: str = "bearer") -> SourceContext:
    found = secret(auth)
    config = {
        "name": "tracker",
        "kind": KIND,
        "url": SITE + "/",
        "credential": "tracker-main",
        "select": {"query": "project:PROJ open"},
    }
    return SourceContext(
        "demo", Path("."), "main", config, time.monotonic() + 30, found, client(transport, found)
    )


def test_a_plugin_tracker_is_registered_as_orch_sources_registers_it(orch: Orchestrator) -> None:
    adapter = sources.get(KIND)
    assert isinstance(adapter, faketracker.Adapter) and KIND in sources.REGISTRY.plugins
    assert KIND not in [a.kind for a in sources.BUILTIN]  # no tracker ships in the package
    assert KIND in orch.source_credential_kinds()  # it needs a credential: a credential kind
    assert os.environ[sources.PLUGINS_ENV] == faketracker.SPEC  # and the children load it
    assert adapter.validate({"url": SITE, "credential": "t", "select": {"query": "a"}}) == []
    assert len(adapter.validate({"url": "http://tracker.example.com"})) == 2
    file = profiles.parse(PROFILE)
    assert file.valid, file.errors
    assert "sources[0].url" in file.known


def test_a_plugin_tracker_reads_through_the_client_with_the_credential() -> None:
    fake = Tracker()
    tasks = sources.checked(sources.get(KIND).fetch(ctx(fake)), KIND)
    assert [(t.external_id, t.title, t.status) for t in tasks] == [
        ("PROJ-1", "Login reset", "In Progress"),
        ("PROJ-2", "Search", "To Do"),
        ("PROJ-3", "Old thing", "Done"),
    ]
    assert tasks[0].description == "Reset by mail.\n- one\n- two"
    assert tasks[0].url == SITE + "/issues/PROJ-1"
    [(url, headers, _)] = fake.calls
    assert url == SITE + "/issues?q=project%3APROJ+open"
    assert headers["Authorization"] == f"Bearer {TOKEN}"
    fake.queued = [ok({"nothing": True})]
    with pytest.raises(SourceError, match="no list of issues"):
        sources.get(KIND).fetch(ctx(fake))


# -- the sync: missing and refused credentials, Retry-After ------------------------------------


def test_a_tracker_syncs_into_the_board(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    result = sync(orch, project)
    assert result["errors"] == {} and result["fetched"] == {"tracker": 3}
    items = {item.title: item for item in orch.board_items(project)}
    assert {name: item.state for name, item in items.items()} == {
        "Login reset": "in_progress",
        "Search": "ready",
        "Old thing": "done",
    }
    assert all(c[1]["Authorization"] == f"Bearer {TOKEN}" for c in tracker.calls)
    assert TOKEN not in json.dumps(result)
    assert orch.source_credentials()[0]["used_by"] == [f"{project}/tracker"]


def test_a_missing_credential_is_reported_and_retried_never_sent_empty(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    monkeypatch.delenv("TRACKER_TOKEN")
    tracked(orch, repo, project)
    result = sync(orch, project)
    assert "TRACKER_TOKEN} is not set" in result["errors"]["tracker"]
    assert tracker.calls == []
    row = source_row(orch, project)
    assert row["failures"] == 1 and row["refused"] is None and row["next_at"]
    assert decisions.listing(orch.store) == []
    assert mirror.due(
        orch.store, project, task_sync.plan_of(orch.store, orch.project(project)), "9999"
    ) == ["tracker"]


def test_a_refused_credential_stops_the_source_with_one_decision(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    owner = lead(orch, project)
    tracker.queued = [Response(401, {}, b"")]
    result = sync(orch, project)
    assert "refused the credential (HTTP 401)" in result["errors"]["tracker"]
    [decision] = decisions.listing(orch.store)
    assert decision.agent_id == owner and "tracker-main" in decision.question
    assert "spartito source credential set tracker-main" in (decision.recommendation or "")
    plan = task_sync.plan_of(orch.store, orch.project(project))
    assert mirror.due(orch.store, project, plan, "9999") == []  # waits, also when due
    calls = len(tracker.calls)
    result = sync(orch, project)  # a forced sync does not ask the host again
    assert "waits to be set again" in result["errors"]["tracker"]
    assert len(tracker.calls) == calls and len(decisions.listing(orch.store)) == 1
    source = task_sync.plan_of(orch.store, orch.project(project)).sources[0]
    again = Refused("refused again", 401)  # e.g. a round that started before it was refused
    assert task_sync.refused(orch.store, project, source, again) is None
    assert len(decisions.listing(orch.store)) == 1
    assert orch.source_ages(project)[project][0]["refused"] == "tracker-main"

    done = orch.set_source_credential("tracker-main", KIND, SITE, env="TRACKER_TOKEN")
    assert done["closed"] == [decision.id] and decisions.listing(orch.store) == []
    assert mirror.due(orch.store, project, plan, "9999") == ["tracker"]
    assert sync(orch, project)["errors"] == {}
    assert source_row(orch, project)["refused"] is None


def test_retry_after_sets_the_next_sync(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    tracker.queued = [Response(429, {"Retry-After": "7200"}, b"")]
    sync(orch, project)
    row = source_row(orch, project)
    assert row["next_at"] >= mirror.later(7100) and row["refused"] is None
    tracker.queued = [Response(503, {}, b"")]
    sync(orch, project)  # no Retry-After: the backoff (2 × 10 min)
    assert source_row(orch, project)["next_at"] <= mirror.later(1300)


def test_a_secret_in_an_adapters_error_is_hidden(
    orch: Orchestrator, repo: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)

    def leaky(self: Any, ctx: SourceContext) -> list[ExternalTask]:
        raise RuntimeError(f"bad token {ctx.secret.value}")

    monkeypatch.setattr(faketracker.Adapter, "fetch", leaky)
    result = sync(orch, project)
    assert TOKEN not in json.dumps(result) and "***" in result["errors"]["tracker"]
    assert TOKEN not in (source_row(orch, project)["error"] or "")


# -- shared fetches --------------------------------------------------------------------------


@pytest.fixture
def two(
    orch: Orchestrator,
    repo: Path,
    project: str,
    tmp_path: Path,
    tracker: Tracker,
    monkeypatch: pytest.MonkeyPatch,
) -> list[str]:
    """Two projects with the same tracker source and credential."""
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    second = other_repo(tmp_path, "repo2")
    other = orch.add_project(str(second), "demo2", "fake").name
    tracked(orch, second, other)
    return [project, other]


def test_one_round_fetches_a_shared_query_once(
    orch: Orchestrator, two: list[str], tracker: Tracker
) -> None:
    tick = task_sync.new_tick()
    for name in two:
        assert sync(orch, name, tick)["fetched"] == {"tracker": 3}
    assert len(tracker.calls) == 1  # once
    assert {i.title for i in orch.board_items(two[1])} == {"Login reset", "Search", "Old thing"}

    sync(orch, two[0], task_sync.new_tick())  # another round: fetched again
    assert len(tracker.calls) == 2
    sync(orch, two[1])  # no round: its own fetch
    assert len(tracker.calls) == 3


def test_a_shared_fetch_needs_the_projects_own_credential(
    orch: Orchestrator, two: list[str], tracker: Tracker, tmp_path: Path
) -> None:
    tick = task_sync.new_tick()
    sync(orch, two[0], tick)
    third = orch.add_project(str(other_repo(tmp_path, "repo3")), "demo3", "fake").name
    tracked(orch, tmp_path / "repo3", third, PROFILE.replace('"tracker-main"', '"other-cred"'))
    result = sync(orch, third, tick)
    assert "'other-cred' is not set" in result["errors"]["tracker"]
    assert orch.board_items(third) == []


# -- bindings and approval ----------------------------------------------------------------


def test_an_approval_binds_its_sources_credentials_and_removal_drops_the_bindings(
    orch: Orchestrator, repo: Path, project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    [row] = credentials.bindings(orch.store, project)
    assert (row["source"], row["credential"], row["kind"], row["host"]) == (
        "tracker", "tracker-main", KIND, "tracker.example.com",
    )  # fmt: skip
    assert orch.profile_status(project).state == "approved"
    orch.remove_project(project)
    assert credentials.bindings(orch.store) == []
    assert [c["name"] for c in orch.source_credentials()] == ["tracker-main"]


def test_an_approval_from_before_bindings_waits_for_reapproval(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    with orch.store.connection() as conn:  # as phase 5 approved it: no binding
        conn.execute("DELETE FROM credential_bindings")
    profiles.forget()
    status = orch.profile_status(project)
    assert status.state == "reapprove" and status.held == ["sources[0].credential"]
    assert "credential" not in status.profile["sources"][0]
    result = sync(orch, project)
    assert "approve the profile again" in result["errors"]["tracker"] and tracker.calls == []

    orch.approve_profile(project)  # the same file: approved again, now bound
    assert orch.profile_status(project).state == "approved"
    assert sync(orch, project)["errors"] == {}


def test_a_changed_url_needs_a_new_approval_to_reach_another_host(
    orch: Orchestrator, repo: Path, project: str, tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_credential(orch, monkeypatch)
    tracked(orch, repo, project)
    put(repo, ".orch/project.toml", PROFILE.replace(SITE, "https://evil.example.com"))
    profiles.forget()
    assert orch.profile_status(project).state == "drift"  # the approved copy applies
    sync(orch, project)
    assert {c[0].split("/")[2] for c in tracker.calls} == {"tracker.example.com"}
    orch.approve_profile(project)
    result = sync(orch, project)
    assert "bound to tracker.example.com, not evil.example.com" in result["errors"]["tracker"]


def test_the_timer_gives_the_children_of_one_tick_one_round(
    orch: Orchestrator, two: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[tuple[str, str | None]] = []
    original = task_sync.run_child

    def child(store: Any, name: str, **kwargs: Any) -> dict[str, Any]:
        seen.append((name, kwargs.get("tick")))
        return {"project": name}

    monkeypatch.setattr(task_sync, "run_child", child)
    timer = task_sync.Timer(lambda: orch)
    assert sorted(timer.once()) == sorted(two)
    assert task_sync.wait_idle(timer, 5)
    assert sorted(name for name, _ in seen) == sorted(two)
    assert len({tick for _, tick in seen}) == 1 and seen[0][1]
    timer.once()
    assert task_sync.wait_idle(timer, 5)
    assert len({tick for _, tick in seen}) == 2  # the next tick is another round

    argv: list[list[str]] = []

    class Proc:
        pid, returncode = 1, 0

        def communicate(self, timeout: float | None = None) -> tuple[str, str]:
            return '{"project": "x"}', ""

    def popen(args: list[str], **kwargs: Any) -> Proc:
        argv.append(args)
        return Proc()

    monkeypatch.setattr(task_sync.subprocess, "Popen", popen)
    original(orch.store, two[0], tick="round-1")
    assert argv[0][-2:] == ["--tick", "round-1"]


def test_a_shared_fetch_counts_every_key_of_the_adapters_own(
    orch: Orchestrator, two: list[str], tracker: Tracker, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two projects that differ only in a key of the adapter's own (here a `fields` key the
    example adapter ignores) do not share a fetch; local keys do not count."""
    approved = PROFILE.replace('poll = "10m"', 'poll = "10m"\nfields = "summary"')
    plan = task_sync.plan_of(orch.store, orch.project(two[0]))
    source = plan.sources[0]
    found = secret()
    base = task_sync.shared_key(KIND, source, found)
    assert task_sync.shared_key(KIND, {**source, "fields": "summary"}, found) != base
    local = {**source, "name": "other", "poll": "1h", "status_map": {}, "credential": "x"}
    assert task_sync.shared_key(KIND, local, found) == base

    # The second project's profile adds `fields`, as a plugin's own key would be.
    monkeypatch.setattr(sources.get(KIND), "keys", ("url", "fields"))
    tracked(orch, Path(orch.project(two[1]).path), two[1], approved)
    tick = task_sync.new_tick()
    for name in two:
        assert sync(orch, name, tick)["fetched"] == {"tracker": 3}
    assert len(tracker.calls) == 2  # one each: not shared


def test_an_env_credential_warns_about_an_mcp_server_using_its_variable(
    orch: Orchestrator, monkeypatch: pytest.MonkeyPatch
) -> None:
    orch.mcp_add("docs-db", command="docs-db-mcp", env={"TOKEN": "${TRACKER_TOKEN}"})
    orch.mcp_add("other", command="other-mcp", env={"TOKEN": "${TRACKER_TOKEN_2}"})
    done = orch.set_source_credential("t", KIND, SITE, env="TRACKER_TOKEN")
    assert len(done["warnings"]) == 1
    assert "MCP server 'docs-db' references ${TRACKER_TOKEN}" in done["warnings"][0]
    assert "loses it" in done["warnings"][0]
    assert orch.set_source_credential("u", KIND, SITE, env="OWN")["warnings"] == []

    args = ["source", "credential", "set", "t", "--kind", KIND, "--url", SITE]
    result = CliRunner().invoke(cli.app, [*args, "--env", "TRACKER_TOKEN"])
    assert result.exit_code == 0 and "warning: MCP server 'docs-db'" in result.output
