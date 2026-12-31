"""Getting a worktree's work out: commit, push, open a pull request.

Until this existed a dispatch ended at a diff sitting in a worktree that only
the container could see, and every result needed extracting by hand.

Three deliberate choices:

**Push to a branch, never to the default.** The branch is the worktree's own
(``pebble/<ws_id>``), so concurrent dispatches cannot collide, and a human
reviews before anything lands.  An agent that has just written code is not the
right thing to be trusted with a force-push to main.

**The pull request is opened by the server itself**, through the host's API.
``gh`` would run git in the worktree, where agents can edit what git starts,
with the token in its environment.

**Every subprocess output is redacted before it is returned.** git echoes
remote URLs on failure, and the caller hands these strings to a model, a
log, and often a Discord channel.
"""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

import httpx

from pebble.core.git_identity import DEFAULT_HOST, redact_credential
from pebble.core.git_proxy import git_access, repo_base
from pebble.core.log import get_logger

if TYPE_CHECKING:
    from pathlib import Path

    from pebble.core.git_identity import ResolvedCredential

log = get_logger(__name__)

_TIMEOUT = 180


class PublishError(RuntimeError):
    """A publish step failed, with output already redacted."""


def _run(
    args: list[str],
    *,
    cwd: Path,
    cred: ResolvedCredential,
    timeout: int = _TIMEOUT,
    push_to: str = "",
) -> str:
    """Run git.  *push_to* is the repository it may push to with *cred*."""
    with git_access(cred, push_to, push=True) as access:
        proc = subprocess.run(  # noqa: S603 - fixed binaries, list args, no shell
            args,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            env=access.env,
        )
        out = access.clean((proc.stdout or "") + (proc.stderr or "")).strip()
    if proc.returncode != 0:
        raise PublishError(f"{args[0]} {args[1] if len(args) > 1 else ''}: {out}"[:2000])
    return out


def current_branch(cwd: Path, cred: ResolvedCredential) -> str:
    return _run(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=cwd, cred=cred)


def pending_changes(cwd: Path, cred: ResolvedCredential) -> str:
    """Porcelain status — empty when the tree is clean.

    ``--intent-to-add`` so a brand-new file counts as pending; without it a
    dispatch whose entire output is new files reads as "nothing to publish".
    """
    _run(["git", "add", "-A", "--intent-to-add"], cwd=cwd, cred=cred)
    return _run(["git", "status", "--porcelain"], cwd=cwd, cred=cred)


def commit_all(cwd: Path, cred: ResolvedCredential, message: str) -> str:
    """Stage and commit everything in the worktree. Returns the short sha."""
    _run(["git", "add", "-A"], cwd=cwd, cred=cred)
    _run(["git", "commit", "-m", message], cwd=cwd, cred=cred)
    return _run(["git", "rev-parse", "--short", "HEAD"], cwd=cwd, cred=cred)


def push_branch(cwd: Path, cred: ResolvedCredential, branch: str, repo_url: str) -> str:
    """Push *branch* to origin, setting upstream on first push.

    *repo_url* is the registered address.  The one in the worktree's config can
    be edited by agents, so the credential does not follow it.

    Worktrees hang off a ``git clone --mirror`` (see ``workspace``), whose
    config sets ``remote.origin.mirror=true`` — and git refuses ANY refspec
    push to a mirror remote ("--mirror can't be combined with refspecs"), so
    every publish failed.  Override it for this one push only: the shared
    mirror config stays as-is for the fetches that rely on it.
    """
    return _run(
        [
            "git",
            "-c",
            "remote.origin.mirror=false",
            "push",
            "-u",
            "origin",
            f"{branch}:refs/heads/{branch}",
        ],
        cwd=cwd,
        cred=cred,
        push_to=repo_url,
    )


def open_pull_request(
    cred: ResolvedCredential,
    repo_url: str,
    *,
    title: str,
    body: str,
    base: str,
    head: str,
    transport: httpx.BaseTransport | None = None,
) -> str:
    """Open a pull request and return its URL.

    One that is already open for *head* is not an error: its URL is returned.
    """
    repo = repo_base(repo_url, cred.host)
    if not cred.ok or not repo:
        raise PublishError(f"no credential for {repo_url}")
    host, path = urlsplit(repo).netloc, urlsplit(repo).path
    api = "https://api.github.com" if host.lower() == DEFAULT_HOST else f"https://{host}/api/v3"
    pulls = f"{api}/repos{path}/pulls"
    headers = {"Authorization": f"Bearer {cred.token}", "Accept": "application/vnd.github+json"}
    try:
        # Redirects: a renamed repository.  httpx drops the token when the host changes.
        with httpx.Client(
            headers=headers, timeout=30, follow_redirects=True, transport=transport
        ) as client:
            new = client.post(
                pulls, json={"title": title, "body": body, "base": base, "head": head}
            )
            if new.status_code == 422 and "already exists" in new.text:
                owner = path.split("/")[1]
                rows = client.get(pulls, params={"head": f"{owner}:{head}", "state": "open"})
                if rows.is_success and rows.json():
                    return str(rows.json()[0]["html_url"])
            if new.status_code != 201:
                detail = redact_credential(new.text, cred)
                raise PublishError(f"the git host answered {new.status_code}: {detail}"[:2000])
            return str(new.json()["html_url"])
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        raise PublishError(f"the git host could not be used: {type(exc).__name__}") from exc
