"""Per-workstream git worktrees — the filesystem a dispatched coding agent works in.

Turnstone's shell tools historically ran with no ``cwd`` of their own, so every
workstream on a node shared one directory.  That is fine for one-off commands and
fatal for coding agents: two concurrent runs would edit the same tree.  This
module gives each workstream an isolated checkout.

Layout under ``$PEBBLE_WORKSPACE`` (``/workspace``, a volume every node
mounts, so a worktree created on one node is visible cluster-wide):

    repos/<repo_id>.git     bare mirror, fetched once and re-used
    ws/<ws_id>/             worktree checked out for one workstream

A bare mirror plus ``git worktree`` (rather than a full clone per workstream) is
deliberate: the object store is shared, so the Nth workstream on a repo costs a
checkout rather than a network clone.

Everything here shells out to ``git`` with argument lists — never a shell string
— and every id is validated against :data:`_SAFE_ID` before it reaches a path,
so a hostile repo name cannot escape the workspace root.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import re
import shutil
import subprocess
import time
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from pebble.core.git_identity import ResolvedCredential, instance_credential
from pebble.core.git_proxy import GitAccess, git_access
from pebble.core.log import get_logger

if TYPE_CHECKING:
    from collections.abc import Iterator

log = get_logger(__name__)

# ids are pebble-generated (hex ws_ids, slugged repo ids); anything else is a
# caller bug or an injection attempt.  Anchored, no dots — no traversal.
_SAFE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")

# git subprocesses are bounded: a hung fetch must not wedge a tool call.
_GIT_TIMEOUT = 300
_DIFF_TIMEOUT = 60

DEFAULT_WORKSPACE = "/workspace"


class WorkspaceError(RuntimeError):
    """Raised for invalid ids, git failures, and missing worktrees."""


@dataclass(frozen=True)
class WorktreeInfo:
    ws_id: str
    repo_id: str
    path: Path
    branch: str
    #: What the person should know, "" for nothing.
    note: str = ""


def workspace_root() -> Path:
    """Root of the shared workspace volume (env-overridable for tests)."""
    return Path(os.environ.get("PEBBLE_WORKSPACE") or DEFAULT_WORKSPACE)


def _validate(kind: str, value: str) -> str:
    if not value or not _SAFE_ID.match(value):
        raise WorkspaceError(f"invalid {kind}: {value!r}")
    return value


def mirror_path(repo_id: str) -> Path:
    return workspace_root() / "repos" / f"{_validate('repo_id', repo_id)}.git"


def worktree_path(ws_id: str) -> Path:
    return workspace_root() / "ws" / _validate("ws_id", ws_id)


#: The credential every git command in this context should use.
#:
#: Cloning a private repo needs the SAME credential that pushes it, and until
#: now only the push path resolved one — a user could link a working token,
#: watch ``publish_work`` use it, and still have ``bind_repo`` fail with
#: "could not read Username" on the repo that token can plainly see.
#:
#: Carried in a ContextVar rather than threaded through every signature: git
#: runs from deep inside worktree/mirror helpers that have no business
#: knowing about users, and the alternative is a user_id argument on a dozen
#: functions that would only pass it along.
_git_cred: ContextVar[ResolvedCredential | None] = ContextVar("workspace_git_cred", default=None)

#: Why this context has no credential, "" when it has one or when no user is
#: acting.  Kept so a remote operation can fail with the actual reason instead
#: of git's "could not read Username", which names neither the user nor the
#: cause.  All three no-credential outcomes exit 128 with different stderr, so
#: the exit code carries nothing and the message has to come from us.
_git_denied: ContextVar[str] = ContextVar("workspace_git_denied", default="")
#: Whether git may use the login of the computer that pebble runs on.
_computers_login: ContextVar[bool] = ContextVar("workspace_computers_login", default=True)


@contextmanager
def acting_user(
    user_id: str, storage: Any = None, *, computers_login: bool = False
) -> Iterator[None]:
    """Run git in this block as *user_id*, or as nobody.

    The credential is resolved ONCE on entry: a database read plus a decrypt
    per git command would be paid on operations that never touch a remote.

    When resolution yields nothing this sets an EMPTY credential rather than
    leaving the ContextVar empty, which would mean the instance's token: on a
    node holding one, a user with nothing linked pushed as the bot, silently.

    Public repositories still clone here: the block runs without credentials,
    not without git.  What it will not do is borrow someone else's, and that of the
    computer itself (its ssh key, its keychain) only with *computers_login*.
    """
    cred: ResolvedCredential | None = None
    why = ""
    if user_id or not computers_login:
        cred = ResolvedCredential(token="", host="", login="", source="none")
        try:
            from pebble.core.access import can_use_instance_push
            from pebble.core.git_identity import git_host, resolve_for_user

            if storage is None:
                from pebble.core.storage._registry import get_storage

                storage = get_storage()
            cred = resolve_for_user(
                storage, user_id, may_use_instance=can_use_instance_push(storage, user_id)
            )
            if not cred.ok:
                why = (
                    f"could not resolve a git credential: {cred.error}"
                    if cred.error
                    else (
                        f"no git credential linked for {cred.host or git_host()}. "
                        "Link a token in the console, or ask an admin for the "
                        "code_push capability to use the instance credential."
                    )
                )
        except Exception:
            # Distinct from "nothing linked": this is a fault, and treating it
            # as an absence would report a settings problem for an outage.
            log.warning("workspace.credential_resolve_failed", user_id=user_id, exc_info=True)
            why = "could not resolve a git credential (see the node logs)"
        if why:
            log.info("workspace.acting_without_credential", user_id=user_id, reason=why)
    computer = _computers_login.set(computers_login)
    token = _git_cred.set(cred)
    denied = _git_denied.set(why)
    try:
        yield
    finally:
        _git_cred.reset(token)
        _git_denied.reset(denied)
        _computers_login.reset(computer)


#: Git's vocabulary for "nobody authenticated me".  Measured against a real
#: private repo with an isolated config: all three failure modes exit 128, so
#: the exit code discriminates nothing and the text is all there is.
#:  - no credential:      "could not read Username for '...': terminal prompts disabled"
#:  - token without access: "Invalid username or token" / "Authentication failed"
_AUTH_FAILURE_MARKERS = (
    "could not read username",
    "could not read password",
    "authentication failed",
    "invalid username or token",
    "terminal prompts disabled",
    "repository not found",  # GitHub's 404-for-403 on a private repo
)


def _looks_like_auth_failure(stderr: str) -> bool:
    low = stderr.lower()
    return any(m in low for m in _AUTH_FAILURE_MARKERS)


def _git(*args: str, cwd: Path | None = None, timeout: int = _GIT_TIMEOUT, remote: str = "") -> str:
    """Run git with an argument list, raising :class:`WorkspaceError` on failure.

    *remote* is the repository this command may read with the credential of
    whoever is acting.  Leave it out for local work.
    """
    cred = _git_cred.get() or instance_credential()
    with git_access(
        cred, remote, computers_login=_computers_login.get(), local=not remote
    ) as access:
        return _run_git(args, cwd, timeout, access)


def _run_git(args: tuple[str, ...], cwd: Path | None, timeout: int, access: GitAccess) -> str:
    cmd = ["git", *args]
    try:
        proc = subprocess.run(  # noqa: S603 - fixed binary, list args, no shell
            cmd,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=access.env,
        )
    except subprocess.TimeoutExpired as exc:
        raise WorkspaceError(f"git {args[0]} timed out after {timeout}s") from exc
    except FileNotFoundError as exc:  # pragma: no cover - git is in the image
        raise WorkspaceError("git is not installed") from exc
    if proc.returncode != 0:
        detail = access.clean(proc.stderr or proc.stdout or "").strip()
        # An auth failure in a context that resolved no credential has one
        # cause worth naming, and git cannot name it: "could not read Username
        # for 'https://github.com'" says nothing about WHO was acting or why
        # nothing answered. Only added when git actually complained about
        # authentication, so an unrelated failure is not mislabelled.
        why = _git_denied.get()
        if why and _looks_like_auth_failure(detail):
            raise WorkspaceError(f"git {args[0]} failed: {why} (git said: {detail[-200:]})")
        raise WorkspaceError(f"git {args[0]} failed: {detail[-400:]}")
    return proc.stdout


@contextlib.contextmanager
def _mirror_lock(mirror: Path, *, timeout: int = 120) -> Iterator[None]:
    """Serialize mutating git operations against one mirror.

    ``git worktree add`` writes upstream tracking config into the mirror, so two
    concurrent adds race on ``config.lock`` and one fails with "could not lock
    config file" — observed under an 8-way concurrent stress run, i.e. two
    Discord users dispatching on the same repo at the same moment.

    ``flock`` (not an in-process lock) because the racers are separate
    processes: several nodes share the ``/workspace`` volume on one Docker host.
    On a single kernel that is exactly the right primitive; a multi-host
    deployment with a network filesystem would need a real distributed lock.
    """
    mirror.mkdir(parents=True, exist_ok=True)
    # Name deliberately NOT renamed with the project: during a rolling
    # restart an old process would hold "turnstone-worktree.lock" while a
    # new one took "pebble-worktree.lock", so the two would stop excluding
    # each other -- reintroducing the concurrent `git worktree add` race
    # this lock exists to prevent.
    lock_path = mirror / "turnstone-worktree.lock"
    # noqa rationale: the fd must OUTLIVE this statement -- the flock is held
    # for the body of the enclosing contextmanager and released by its
    # finally.  A `with` block here would close the fd immediately and drop
    # the lock, defeating the point.
    fd = os.open(str(lock_path), os.O_CREAT | os.O_RDWR, 0o644)  # noqa: SIM115
    try:
        deadline = time.monotonic() + timeout
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise WorkspaceError(
                        f"timed out waiting {timeout}s for the worktree lock on {mirror.name}"
                    ) from None
                time.sleep(0.05)
        try:
            yield
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        with contextlib.suppress(OSError):
            os.close(fd)


#: The remote's branches, kept apart from those of the chats.  Mirrors made by
#: ``clone --mirror`` had both in one place, and a refresh deleted every branch
#: that was not pushed yet.
_REMOTE_BRANCHES = "+refs/heads/*:refs/remotes/origin/*"


def _separate_remote_branches(mirror: Path, *, timeout: int = 120) -> None:
    """Make git in the worktrees safe, also for older mirrors.

    In those a plain ``git push`` made the remote a copy of the mirror: it
    deleted what was missing here and reset the rest.
    """
    git_dir = ("--git-dir", str(mirror))
    with contextlib.suppress(WorkspaceError):  # git fails if one is not set
        fetch = _git(*git_dir, "config", "--get-all", "remote.origin.fetch").split()
        if fetch == [_REMOTE_BRANCHES] and (
            _git(*git_dir, "config", "--get-all", "remote.origin.mirror").split() == ["false"]
        ):
            return
    with _mirror_lock(mirror, timeout=timeout):
        _git(*git_dir, "config", "--replace-all", "remote.origin.fetch", _REMOTE_BRANCHES)
        _git(*git_dir, "config", "--replace-all", "remote.origin.mirror", "false")


def separate_all_mirrors() -> None:
    """At the start of a node, for worktrees that are already there."""
    for mirror in sorted((workspace_root() / "repos").glob("*.git")):
        try:
            _separate_remote_branches(mirror, timeout=10)
        except (WorkspaceError, OSError):
            # Tried again before anything is dispatched there.
            log.warning("workspace.mirror_not_converted", mirror=mirror.name, exc_info=True)


#: https://host/path, ssh://name@host/path or name@host:path.  Nothing that git takes for a folder
#: on this machine, an option or another program (``ext::``).  Not with ``:443``: the login for
#: a host goes by its name alone.
_REPO_ADDRESS = re.compile(
    r"(?:https://|ssh://(?:[A-Za-z0-9_][\w.-]*@)?)[A-Za-z0-9][\w.-]*(?::(?!0*443/)\d+)?/[^\s\\]+"
    r"|[A-Za-z0-9_][\w.-]*@[A-Za-z0-9][\w.-]*:[^\s\\:-][^\s\\]*",
    re.ASCII,
)
NOT_AN_ADDRESS = (
    "only https:// and ssh addresses of a repository can be bound, without the usual port 443"
)
NOT_BY_SSH = (
    "an ssh address is fetched with the key of the computer pebble runs on, which is for "
    "administrators. Use the https:// address, which goes with your own login"
)


def is_repo_address(url: str) -> bool:
    """Whether *url* is somewhere else, where a login decides who may read it."""
    return bool(_REPO_ADDRESS.fullmatch(url))


def is_ssh_address(url: str) -> bool:
    return url.startswith("ssh://") or "@" in url.split("/", 1)[0]


def ensure_mirror(
    repo_id: str, git_url: str, notes: list[str] | None = None, *, older_copy: bool = False
) -> Path:
    """Create (or refresh) the bare mirror for *repo_id*.

    Idempotent: the first call clones, later calls fetch, each time with the login of
    whoever is acting.  If that fails on an existing mirror they get nothing, since the
    copy may hold what their login cannot read.  With *older_copy* they get it as it is,
    and *notes* says so.
    """
    if not is_repo_address(git_url):  # also for what was registered before
        raise WorkspaceError(NOT_AN_ADDRESS)
    if is_ssh_address(git_url) and not _computers_login.get():
        raise WorkspaceError(NOT_BY_SSH)
    path = mirror_path(repo_id)
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        log.info("workspace.mirror_clone", repo_id=repo_id)
        _git("clone", "--bare", "--single-branch", git_url, str(path), remote=git_url)
    try:
        _separate_remote_branches(path)
        # The registered address: agents can edit the one in the config.
        fetch = ("fetch", "--prune", git_url, _REMOTE_BRANCHES)
        _git("--git-dir", str(path), *fetch, remote=git_url)
    except WorkspaceError as exc:
        log.warning("workspace.mirror_fetch_failed", repo_id=repo_id, exc_info=True)
        if not older_copy:
            why = _git_denied.get()
            raise WorkspaceError(
                "your login cannot read this repository, or the other side does not answer"
                + (f" ({why})" if why else "")
            ) from None
        if notes is not None:
            notes.append(
                "Could not get the newest state, so this starts from an older copy and "
                f"may miss recent commits. {exc}"
            )
    return path


def default_branch(repo_id: str) -> str:
    """The mirror's own HEAD branch, or "" if it can't be determined.

    Authoritative in a way a registered ``default_branch`` column is not: a repo
    row can say "main" while the remote actually uses "master", which fails the
    checkout with an opaque "invalid reference".
    """
    try:
        out = _git("--git-dir", str(mirror_path(repo_id)), "symbolic-ref", "HEAD", timeout=30)
    except WorkspaceError:
        return ""
    return out.strip().rsplit("/", 1)[-1]


def _existing_worktree(repo_id: str, ws_id: str, branch: str) -> WorktreeInfo:
    wt = worktree_path(ws_id)
    _check_repo(wt, repo_id)
    with contextlib.suppress(WorkspaceError):
        # The person or an agent may have switched to another one.
        branch = _git("symbolic-ref", "--short", "HEAD", cwd=wt, timeout=30).strip()
    return WorktreeInfo(ws_id, repo_id, wt, branch, _lost_branch(wt))


def _find_ref(mirror: Path, name: str) -> str:
    """*name* as the remote has it, else as a local ref or commit, else ""."""
    if not name or name.startswith("-"):
        return ""
    for ref in (f"refs/remotes/origin/{name}", name):
        with contextlib.suppress(WorkspaceError):
            _git("--git-dir", str(mirror), "rev-parse", "--verify", f"{ref}^{{commit}}", timeout=30)
            return ref
    return ""


def _lost_branch(wt: Path) -> str:
    """What to say if the branch of *wt* is gone, "" if it is there."""
    with contextlib.suppress(WorkspaceError):
        _git("rev-parse", "--verify", "HEAD^{commit}", cwd=wt, timeout=30)
        return ""
    try:
        ref = _git("symbolic-ref", "HEAD", cwd=wt, timeout=30).strip()
        git_dir = Path(_git("rev-parse", "--absolute-git-dir", cwd=wt, timeout=30).strip())
        lines = (git_dir / "logs" / "HEAD").read_text("utf-8", "replace").splitlines()
        # Lines of "old new ...".  All zeros: the branch was deleted.
        commit = [c for line in lines if (c := line.split()[1]).strip("0")][-1]
        _git("cat-file", "-e", f"{commit}^{{commit}}", cwd=wt, timeout=30)
    except (WorkspaceError, OSError, IndexError):
        return "The branch of this worktree is gone. The files are still there."
    return (
        f"The branch {ref.removeprefix('refs/heads/')} of this worktree is gone. The files are "
        f"still there. To bring it back with its commits: git update-ref {ref} {commit}"
    )


def _check_repo(wt: Path, repo_id: str) -> None:
    """Refuse a worktree of another repository.

    Its files would be pushed to the address of *repo_id*.
    """
    if _repo_of_worktree(wt) != repo_id:
        raise WorkspaceError(
            "this chat already has files of another repository. Start a new chat for this one, "
            "or bind the first one again"
        )


def check_worktree(repo_id: str, ws_id: str) -> None:
    """Raise unless it is safe to push from the worktree of *ws_id* to *repo_id*."""
    wt = worktree_path(ws_id)
    if not wt.exists():
        return
    if repo_id:
        _check_repo(wt, repo_id)
    owner = _repo_of_worktree(wt)
    if not owner:
        return
    _separate_remote_branches(mirror_path(owner))
    if lost := _lost_branch(wt):
        raise WorkspaceError(lost)


def create_worktree(
    repo_id: str,
    ws_id: str,
    *,
    base_ref: str = "HEAD",
    branch: str = "",
) -> WorktreeInfo:
    """Check out an isolated worktree for *ws_id* on a fresh branch.

    Reuses the existing worktree when one is already checked out, so a resumed
    or reactivated workstream returns to the tree it was working in rather than
    losing in-progress edits.
    """
    mirror = mirror_path(repo_id)
    if not mirror.exists():
        raise WorkspaceError(f"repo {repo_id} has no mirror; call ensure_mirror first")
    wt = worktree_path(ws_id)
    target_branch = branch or f"pebble/{ws_id[:12]}"
    if wt.exists():
        return _existing_worktree(repo_id, ws_id, target_branch)
    wt.parent.mkdir(parents=True, exist_ok=True)
    with _mirror_lock(mirror):
        # Re-check inside the lock: a concurrent caller for the SAME ws_id may
        # have created it while we waited.
        if wt.exists():
            return _existing_worktree(repo_id, ws_id, target_branch)
        # Prune first: a worktree dir deleted out from under git leaves a stale
        # admin entry that makes `worktree add` fail with "already registered".
        try:
            _git("--git-dir", str(mirror), "worktree", "prune")
        except WorkspaceError:
            log.debug("workspace.prune_failed", repo_id=repo_id, exc_info=True)
        # The branch of an earlier worktree may hold commits nobody pushed.
        note = ""
        add = ("--git-dir", str(mirror), "worktree", "add", "--force")
        with contextlib.suppress(WorkspaceError):
            local = f"refs/heads/{target_branch}"
            _git("--git-dir", str(mirror), "rev-parse", "--verify", local, timeout=30)
            note = f"The branch {target_branch} was there already, so this continues from it."
        if note:
            _git(*add, str(wt), target_branch)
            _write_local_excludes(mirror)
            return WorktreeInfo(ws_id, repo_id, wt, target_branch, note)
        # A registered default_branch can disagree with the remote's real HEAD
        # ("main" vs "master"), which fails with an opaque "invalid reference".
        # Fall back to what the mirror actually has rather than surfacing that.
        start = _find_ref(mirror, base_ref) if base_ref != "HEAD" else ""
        if not start:
            fallback = default_branch(repo_id)
            start = _find_ref(mirror, fallback) or "HEAD"
            if base_ref not in ("", "HEAD"):
                log.info(
                    "workspace.base_ref_fallback",
                    repo_id=repo_id,
                    requested=base_ref,
                    resolved=start,
                )
        _git(
            *add,
            # --no-track avoids writing upstream config into the shared mirror,
            # which is what made concurrent adds contend on config.lock at all.
            "--no-track",
            "-b",
            target_branch,
            str(wt),
            start,
        )
    _write_local_excludes(mirror)
    log.info("workspace.worktree_created", ws_id=ws_id, repo_id=repo_id, branch=target_branch)
    return WorktreeInfo(ws_id=ws_id, repo_id=repo_id, path=wt, branch=target_branch)


# Build/venv droppings a dispatched agent creates by merely RUNNING the code it
# just wrote (a verification step is normal and desirable).  Without this a
# review diff is polluted with .pyc blobs and node_modules — observed on the
# first live dispatch.  These go in the worktree's private exclude file rather
# than .gitignore so the repo's own tracked config is never modified.
_LOCAL_EXCLUDES = (
    "__pycache__/",
    "*.py[cod]",
    ".pytest_cache/",
    ".ruff_cache/",
    ".mypy_cache/",
    "node_modules/",
    # The code-graph index is pebble infrastructure living inside the
    # worktree; it showed up in a review diff on the first repo that used it.
    ".codegraph/",
    ".venv/",
    "venv/",
    ".DS_Store",
)


def _write_local_excludes(mirror: Path) -> None:
    """Install build-artifact excludes for every worktree of this mirror.

    Written to the mirror's ``info/exclude`` — the COMMON git dir — because git
    resolves ``info/exclude`` there, not in a linked worktree's private admin
    directory.  It is turnstone-owned infrastructure, so the checked-out repo's
    tracked ``.gitignore`` is never touched.
    """
    try:
        target = mirror / "info"
        target.mkdir(parents=True, exist_ok=True)
        (target / "exclude").write_text("\n".join(_LOCAL_EXCLUDES) + "\n", encoding="utf-8")
    except OSError:
        # Cosmetic only — a noisier diff must never fail a dispatch.
        log.debug("workspace.excludes_failed", path=str(mirror), exc_info=True)


def remove_worktree(repo_id: str, ws_id: str) -> bool:
    """Tear down a workstream's worktree.  Returns True if one was removed."""
    wt = worktree_path(ws_id)
    if not wt.exists():
        return False
    mirror = mirror_path(repo_id)
    try:
        with _mirror_lock(mirror):
            _git("--git-dir", str(mirror), "worktree", "remove", "--force", str(wt))
    except WorkspaceError:
        # Fall back to rm -rf + prune: a corrupt admin entry must not strand
        # the directory forever.
        log.warning("workspace.worktree_remove_fallback", ws_id=ws_id, exc_info=True)
        shutil.rmtree(wt, ignore_errors=True)
        with_suppressed = True
        try:
            _git("--git-dir", str(mirror), "worktree", "prune")
        except WorkspaceError:
            with_suppressed = False
        log.debug("workspace.pruned", ws_id=ws_id, ok=with_suppressed)
    return True


def is_dirty(ws_id: str) -> bool:
    """Whether a worktree holds uncommitted work.

    Consulted before reaping: a worktree can contain a diff nobody has reviewed
    yet, and deleting that is data loss, not cleanup.
    """
    wt = worktree_path(ws_id)
    if not wt.exists():
        return False
    try:
        out = _git("status", "--porcelain", cwd=wt, timeout=_DIFF_TIMEOUT)
    except WorkspaceError:
        # Unreadable status means unknown, and unknown must not be deleted.
        return True
    return bool(out.strip())


def reap_worktree(repo_id: str, ws_id: str, *, force: bool = False) -> tuple[bool, str]:
    """Remove a finished workstream's worktree, refusing to discard live work.

    Worktrees were previously never removed at all, so every workstream that
    bound a repo left one behind forever.  Reaping is therefore worth doing —
    but a worktree with uncommitted changes is a result the operator may not
    have looked at yet, so it survives unless ``force``.
    """
    wt = worktree_path(ws_id)
    if not wt.exists():
        return False, "no worktree"
    if not force and is_dirty(ws_id):
        return False, "kept: uncommitted changes"
    removed = remove_worktree(repo_id, ws_id)
    return removed, "removed" if removed else "no worktree"


def reap_orphaned_worktrees(
    active_ws_ids: set[str], *, force: bool = False
) -> list[tuple[str, str]]:
    """Reap worktrees whose workstream no longer exists.

    The repo a worktree came from is recovered from its own git metadata rather
    than the database, so this still works for rows that were deleted outright.
    """
    root = workspace_root() / "ws"
    if not root.is_dir():
        return []
    out: list[tuple[str, str]] = []
    for path in sorted(root.iterdir()):
        if not path.is_dir() or path.name in active_ws_ids:
            continue
        repo_id = _repo_of_worktree(path)
        if not repo_id:
            out.append((path.name, "kept: unknown repo"))
            continue
        ok, detail = reap_worktree(repo_id, path.name, force=force)
        out.append((path.name, detail if ok else detail))
    return out


def _repo_of_worktree(worktree: Path) -> str:
    """Recover the mirror a worktree belongs to, from its .git pointer."""
    pointer = worktree / ".git"
    try:
        if pointer.is_file():
            text = pointer.read_text(encoding="utf-8", errors="replace").strip()
            if text.startswith("gitdir:"):
                # <root>/repos/<repo_id>.git/worktrees/<ws_id>
                parts = Path(text.split(":", 1)[1].strip()).parts
                for part in parts:
                    if part.endswith(".git"):
                        return part[:-4]
    except OSError:
        return ""
    return ""


def worktree_diff(ws_id: str, *, max_bytes: int = 200_000) -> str:
    """Unified diff of everything the agent changed, including new files.

    ``add --intent-to-add`` registers untracked files so they show up in the
    diff as additions — without it a dispatched agent that creates a new module
    would produce an empty patch and look like it did nothing.
    """
    wt = worktree_path(ws_id)
    if not wt.exists():
        raise WorkspaceError(f"no worktree for workstream {ws_id}")
    try:
        _git("add", "-A", "--intent-to-add", ".", cwd=wt, timeout=_DIFF_TIMEOUT)
    except WorkspaceError:
        log.debug("workspace.intent_to_add_failed", ws_id=ws_id, exc_info=True)
    out = _git("diff", cwd=wt, timeout=_DIFF_TIMEOUT)
    if len(out) > max_bytes:
        return out[:max_bytes] + f"\n... [diff truncated at {max_bytes} bytes]\n"
    return out


def worktree_stat(ws_id: str) -> str:
    """``--stat`` summary of the worktree's changes (cheap, for headers).

    Registers untracked files first for the same reason :func:`worktree_diff`
    does: without it a dispatch that only CREATES files (a .gitignore, a new
    module) reports an empty summary and reads as having done nothing.
    """
    wt = worktree_path(ws_id)
    if not wt.exists():
        raise WorkspaceError(f"no worktree for workstream {ws_id}")
    try:
        _git("add", "-A", "--intent-to-add", ".", cwd=wt, timeout=_DIFF_TIMEOUT)
    except WorkspaceError:
        log.debug("workspace.intent_to_add_failed", ws_id=ws_id, exc_info=True)
    return _git("diff", "--stat", cwd=wt, timeout=_DIFF_TIMEOUT).strip()


def resolve_cwd(ws_id: str) -> str | None:
    """Working directory for a workstream's shell tools, or None if unbound.

    Returns ``None`` (rather than raising) when the workstream has no worktree,
    so the shell tools keep their legacy behavior for every non-coding session.
    """
    if not ws_id or not _SAFE_ID.match(ws_id):
        return None
    wt = workspace_root() / "ws" / ws_id
    return str(wt) if wt.is_dir() else None
