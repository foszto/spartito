"""Project profiles for the interfaces (profiles.py has the file, its checks and the
approvals; discovery.py the scan, the pins and drift): a project's profile as it stands, its
check, discovery, proposals, approving and revoking it, drift.

Approving and revoking are the owner's alone (the command line, or the answer to a proposal's
decision), never an agent's: an approved profile is what later versions let a project's own
files decide. Reading is open to the orchestrator and, for its own project, a lead
(get_project_profile, list_projects); so is proposing (propose_project_profile), which only
opens a decision for the owner.

A proposal's decision offers three answers (PROPOSAL_OPTIONS): approve and commit (the
approval is recorded, and the proposer is asked to have a worker commit the file through the
project's pull request flow; the approved copy applies meanwhile), approve and keep private
(Spartito writes the file into the main checkout, untracked) or reject. Any other answer
rejects it too and reaches the proposer as written, e.g. what to change.
"""

from __future__ import annotations

import contextlib
import errno
import os
import secrets
import stat
from typing import Any, Protocol

from .. import config, decisions, discovery, git, profiles
from ..errors import OrchestratorError
from ..models import Agent, Project, Run
from ..sources import credentials, mirror
from ..store import Store

COMMIT, PRIVATE, REJECT = "approve and commit", "approve, keep private", "reject"
PROPOSAL_OPTIONS = [COMMIT, PRIVATE, REJECT]


class Facade(Protocol):
    """What these functions use of the facade (they are its methods)."""

    store: Store

    def project(self, name: str) -> Project: ...

    def agent(self, agent_id: str) -> Agent: ...

    def is_lead(self, agent: Agent) -> bool: ...

    def send(self, agent_id: str, message: str, *args: Any, **kwargs: Any) -> Run: ...


def profile_status(orch: Facade, project: str) -> profiles.Status:
    """The project's profile: state, the file, the approval that counts and what applies."""
    found = orch.project(project)
    return profiles.status(orch.store, found.name, found.path)


def profile_summary(orch: Facade, project: Project) -> dict[str, Any]:
    """The compact form list_projects shows. Never raises: one project's profile that
    cannot be read must not break the listing of all of them, so a failure is shown as
    state "unavailable" with its reason."""
    try:
        summary = profiles.status(orch.store, project.name, project.path).summary()
        if summary.get("sources"):  # each with whether its last sync worked, and when
            synced = {
                row["name"]: row
                for row in mirror.ages(orch.store, [project.name]).get(project.name, [])
            }
            for source in summary["sources"]:
                if row := synced.get(source["name"]):
                    source["ok"] = row["error"] is None and row["last_ok_at"] is not None
                    source["last_ok_at"] = row["last_ok_at"]
        return summary
    except Exception as exc:
        return {"state": profiles.UNAVAILABLE, "error": f"{type(exc).__name__}: {exc}"[:200]}


def effective_profile(orch: Facade, project: str) -> dict[str, Any] | None:
    """The profile that applies to the project (the approved file, else the approved copy),
    None when none does."""
    return profile_status(orch, project).profile


def lint_profile(orch: Facade, project: str) -> profiles.File:
    """The project's profile file, read from its main checkout and checked."""
    return profiles.read(orch.project(project).path)


def approve_profile(orch: Facade, project: str, sha256: str | None = None) -> profiles.Status:
    """Approve the profile file as it is now, revoking the approval before. `sha256`: the
    hash the owner was shown; refused when the file no longer has it. An approval of the same
    hash that counts already is kept as it is."""
    found = orch.project(project)
    file = profiles.read(found.path)
    if not file.exists:
        raise OrchestratorError(f"project '{found.name}' has no profile file ({file.path})")
    if not file.valid:
        raise OrchestratorError(
            f"the profile of '{found.name}' has errors: {'; '.join(file.errors)}"
        )
    if sha256 is not None and sha256 != file.sha256:
        raise OrchestratorError(
            f"the profile of '{found.name}' changed since it was shown (sha256 {file.sha256});"
            " check it again"
        )
    current = profiles.latest(orch.store, found.name)
    assert file.data is not None
    pins = discovery.pins(file.data, found.path)
    if (
        current is None
        or current.sha256 != file.sha256
        or current.known != set(file.known)
        or discovery.pin_hashes(current.pinned) != discovery.pin_hashes(pins)
        or "inventory" not in current.pinned
        or credentials.unbound(orch.store, found.name, current.id, file.data)
    ):
        profiles.approve(orch.store, found.name, file, pins)
        discovery.settle(orch.store, found)
    return profiles.status(orch.store, found.name, found.path)


def revoke_profile(orch: Facade, project: str) -> profiles.Approval:
    """Revoke the approval that counts; refused when there is none."""
    found = orch.project(project)
    revoked = profiles.revoke(orch.store, found.name)
    if revoked is None:
        raise OrchestratorError(f"project '{found.name}' has no approved profile")
    return revoked


# -- discovery, drift ---------------------------------------------------------


def discover_project(orch: Facade, project: str) -> discovery.Scan:
    """What the project's main checkout defines (read only): agent definitions, skills,
    commands, rules files, MCP servers, hooks, task-file candidates, recent branches."""
    return discovery.scan_project(orch.project(project))


def profile_drift(orch: Facade, project: str) -> discovery.Drift:
    """How the project differs from its approved profile, fully checked."""
    return discovery.drift(orch.store, orch.project(project))


# -- proposals ------------------------------------------------------------------


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _grants(pins: dict[str, Any]) -> str:
    entries = pins.get("entries") or {}
    servers = sorted({key.rpartition(":")[2] for key in entries if key.startswith("mcp:")})
    agents = sorted(key.partition(":")[2] for key in entries if key.startswith("agent:"))
    parts = [f"MCP servers {', '.join(servers)}"] if servers else []
    parts += [f"agent definitions {', '.join(agents)}"] if agents else []
    missing = pins.get("missing") or []
    parts += [f"not found: {', '.join(missing)}"] if missing else []
    return "; ".join(parts) or "none"


def _question(project: str, file: profiles.File, pins: dict[str, Any]) -> str:
    data = file.data or {}
    roles = data.get("roles") or {}
    mapped = ", ".join(
        f"{slot}=" + "/".join(f"{k}:{v}" for k, v in m.items() if k != "missing")
        for slot, m in roles.items()
        if isinstance(m, dict)
    )
    sources = ", ".join(
        f"{s.get('name')} ({s.get('kind')}"
        + (f", credential {s['credential']}" if s.get("credential") else "")
        + (f", {s['url']}" if s.get("url") else "")
        + ")"
        for s in data.get("sources") or []
        if isinstance(s, dict)
    )
    text = (
        f"Approve the project profile proposed for '{project}' (sha256 {(file.sha256 or '')[:12]})?"
        f" Grants: {_grants(pins)}."
        + (f" Roles: {mapped}." if mapped else "")
        + (f" Sources: {sources}." if sources else "")
        + (f" Summary: {data['summary']}" if data.get("summary") else "")
    )
    return _clip(" ".join(text.split()), decisions.QUESTION_CHARS)


def propose_profile(orch: Facade, project: str, text: Any, agent_id: str) -> dict[str, Any]:
    """Store a drafted profile as the project's proposal and open a decision for the owner
    (recorded for `agent_id`, the proposer). The caller's access (the orchestrator, or the
    project's lead) is checked by the interface. Refused: a profile with errors, one larger
    than profiles.MAX_BYTES."""
    found = orch.project(project)
    agent = orch.agent(agent_id)
    if agent.project not in (None, found.name):
        raise OrchestratorError(f"you may only act within project '{agent.project}'")
    if not isinstance(text, str) or not text.strip():
        raise OrchestratorError("toml must be the profile's text")
    if len(text.encode("utf-8")) > profiles.MAX_BYTES:
        raise OrchestratorError(f"the profile is too large (at most {profiles.MAX_BYTES} bytes)")
    file = profiles.parse(text.removeprefix("\ufeff"), profiles.path_of(found.path))
    if not file.valid or file.data is None:
        raise OrchestratorError("the profile has errors: " + "; ".join(file.errors))
    pins = discovery.pins(file.data, found.path)
    row, superseded = profiles.propose(orch.store, found.name, file, pins)
    for decision_id in superseded:
        decisions.supersede(orch.store, decision_id, f"superseded by proposal #{row.id}")
    cli = config.CLI_NAME
    recommendation = (
        f"Read the grants in full first: `{cli} project profile show {found.name}` (or the"
        " lead's Profile tab) lists each MCP server entry and agent definition. Commit shares"
        " the profile with everyone who clones the repository; private keeps it in this"
        " checkout only."
    )
    if profiles.grants_servers(pins):
        recommendation += f" {profiles.SERVER_RISK}"
    try:
        decision = decisions.record(
            orch.store, agent, _question(found.name, file, pins), PROPOSAL_OPTIONS, recommendation
        )
    except BaseException:
        profiles.drop_proposal(orch.store, row.id)
        raise
    profiles.set_decision(orch.store, row.id, decision.id)
    return {
        "proposal": row.id,
        "decision_id": decision.id,
        "sha256": row.sha256,
        "grants": sorted((pins.get("entries") or {}).keys()),
        "not_found": pins.get("missing") or [],
        "unknown_keys": file.unknown,
        "superseded_decisions": superseded,
    }


class PrivateFile:
    """Writing the approved text to the main checkout's `.orch/project.toml`, untracked, in
    step with the approval (answer_proposal):

    - `prepare()` checks and writes a temporary file beside it. `.orch` is opened once,
      without following a link (O_NOFOLLOW), and every later step works relative to that
      open directory, so a link put in its place meanwhile is never written through.
    - `place()`, inside the approval's transaction, keeps the file it replaces (a hard link)
      and moves the new one into place; an error rolls the approval back.
    - `undo()` puts the earlier file back (the approval could not be committed);
      `close()` drops what is left over.

    Refused, with the reason: a tracked file (it would change a committed file), `.orch` or
    the file a link, `.orch` not a directory, the file a directory."""

    def __init__(self, project: Project, text: str) -> None:
        self.project, self.text = project, text
        self.rel = f".orch/{profiles.FILENAME}"
        self.dir_fd: int | None = None
        self.temp: str | None = None
        self.backup: str | None = None
        self.placed = False

    def _refuse(self, why: str) -> OrchestratorError:
        return OrchestratorError(f"cannot keep the profile private: {self.rel} {why}")

    def prepare(self) -> None:
        try:
            tracked = git.git(
                self.project.path, "ls-files", "--", self.rel, timeout=discovery.GIT_SECONDS
            )
        except git.GitError as exc:
            raise OrchestratorError(f"cannot tell whether {self.rel} is tracked: {exc}") from None
        if tracked:
            raise self._refuse(
                "is tracked in git: keeping it private would change a committed file;"
                " answer with commit, or untrack it first"
            )
        flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        root_fd = os.open(self.project.path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            with contextlib.suppress(FileExistsError):
                os.mkdir(".orch", dir_fd=root_fd)
            folder = os.lstat(".orch", dir_fd=root_fd)
            if stat.S_ISLNK(folder.st_mode):
                raise self._refuse("cannot be written: .orch is a link")
            if not stat.S_ISDIR(folder.st_mode):
                raise self._refuse("cannot be written: .orch is not a folder")
            try:  # a link put there since the check is not followed
                self.dir_fd = os.open(".orch", flags, dir_fd=root_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise self._refuse("cannot be written: .orch changed while written") from None
                raise
        finally:
            os.close(root_fd)
        self._check_target()
        name = f".project-{secrets.token_hex(8)}.toml"
        # Mode 0666 less the umask, as any file the owner writes (not mkstemp's 0600).
        fd = os.open(
            name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o666, dir_fd=self.dir_fd
        )
        self.temp = name
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(self.text)
            handle.flush()
            os.fsync(handle.fileno())

    def _check_target(self) -> bool:
        """Whether the file exists now; refused when it is a link or not a regular file."""
        try:
            info = os.lstat(profiles.FILENAME, dir_fd=self.dir_fd)
        except FileNotFoundError:
            return False
        if stat.S_ISLNK(info.st_mode):
            raise self._refuse("is a link")
        if stat.S_ISDIR(info.st_mode):
            raise self._refuse("is a directory")
        if not stat.S_ISREG(info.st_mode):
            raise self._refuse("is not a regular file")
        return True

    def place(self) -> None:
        assert self.dir_fd is not None and self.temp is not None
        if self._check_target():  # checked again: it may have changed since prepare
            self.backup = f".project-{secrets.token_hex(8)}.previous"
            os.link(profiles.FILENAME, self.backup, src_dir_fd=self.dir_fd,
                    dst_dir_fd=self.dir_fd, follow_symlinks=False)  # fmt: skip
        try:
            os.replace(self.temp, profiles.FILENAME, src_dir_fd=self.dir_fd,
                       dst_dir_fd=self.dir_fd)  # fmt: skip
        except IsADirectoryError:
            raise self._refuse("is a directory") from None
        self.temp, self.placed = None, True

    def undo(self) -> None:
        if not self.placed or self.dir_fd is None:
            return
        if self.backup:
            os.replace(self.backup, profiles.FILENAME, src_dir_fd=self.dir_fd,
                       dst_dir_fd=self.dir_fd)  # fmt: skip
            self.backup = None
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(profiles.FILENAME, dir_fd=self.dir_fd)
        self.placed = False

    def close(self) -> None:
        if self.dir_fd is None:
            return
        for name in (self.temp, self.backup):
            if name:
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(name, dir_fd=self.dir_fd)
        os.close(self.dir_fd)
        self.dir_fd = None


def _approve(orch: Facade, row: profiles.Approval, pins: dict[str, Any], private: bool) -> None:
    """Approve a proposal; with `private`, also write its file, both or neither: the file
    is moved into place inside the approval's transaction, and put back as it was when the
    approval is not committed."""
    if not private:
        try:
            profiles.approve_proposal(orch.store, row.id, pins)
        except ValueError as exc:
            raise OrchestratorError(str(exc)) from None
        return
    writer = PrivateFile(orch.project(row.project), row.text or "")
    try:
        try:
            writer.prepare()
        except OrchestratorError:
            raise
        except OSError as exc:
            raise writer._refuse(f"cannot be written: {exc.strerror or exc}") from None
        try:
            profiles.approve_proposal(orch.store, row.id, pins, during=writer.place)
        except ValueError as exc:
            writer.undo()
            raise OrchestratorError(str(exc)) from None
        except OrchestratorError:
            writer.undo()
            raise
        except OSError as exc:
            writer.undo()
            raise writer._refuse(f"cannot be written: {exc.strerror or exc}") from None
        except BaseException:
            writer.undo()
            raise
    finally:
        writer.close()


def answer_proposal(orch: Facade, decision_id: int, answer: Any) -> dict[str, Any] | None:
    """Answer the decision of a profile proposal; None when the decision asks about none
    (the caller answers it as any other). Approving takes the pins again and refuses when
    a grant changed since the proposal was shown."""
    row = profiles.of_decision(orch.store, decision_id)
    decision = decisions.get(orch.store, decision_id)
    if row is None or decision is None or decision.state != decisions.OPEN:
        return None
    try:
        text = decisions.choose(decision, answer)
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from None
    choice = text.strip().lower()
    approving = choice in (COMMIT, PRIVATE)
    if not approving and choice.startswith("approve"):
        raise OrchestratorError(
            f"say how to keep it: 1 ({COMMIT}) or 2 ({PRIVATE}); 3 ({REJECT}) rejects it"
        )
    extra = ""
    if approving and orch.store.get_agent(decision.agent_id) is not None:
        if row.state != profiles.ROW_PROPOSED:
            raise OrchestratorError(f"the proposal is {row.state}")
        project = orch.project(row.project)
        pins = discovery.pins(row.data, project.path)
        if discovery.pin_hashes(pins) != discovery.pin_hashes(row.pinned):
            raise OrchestratorError(
                "a grant changed since the proposal was made (an MCP server entry or an agent"
                " definition); reject it and ask for a new proposal"
            )
        _approve(orch, row, pins, private=choice == PRIVATE)
        discovery.settle(orch.store, project)
        rel = f".orch/{profiles.FILENAME}"
        if choice == PRIVATE:
            extra = (
                f"\nSpartito wrote {rel} into the main checkout, untracked; the owner keeps it"
                " out of git. The profile is approved."
            )
        else:
            extra = (
                f"\nThe profile is approved (sha256 {row.sha256}). Have a worker write {rel}"
                " with exactly this text and commit it through the project's pull request"
                " flow; until it reaches the main checkout the approved copy applies.\n\n"
                f"```toml\n{(row.text or '').rstrip()}\n```"
            )
    elif not approving:
        profiles.reject_proposal(orch.store, row.id)
    try:
        closed, run_id = decisions.answer(
            orch.store,
            decision_id,
            text,
            lambda agent_id, message: orch.send(agent_id, message + extra).id,
        )
    except ValueError as exc:
        raise OrchestratorError(str(exc)) from None
    status = profiles.status(orch.store, row.project, orch.project(row.project).path)
    return {
        "decision": closed.to_dict(),
        "agent_id": closed.agent_id,
        "run_id": run_id,
        "profile": status.state,
    }
