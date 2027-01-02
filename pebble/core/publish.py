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
from pebble.core.git_proxy import ADDRESS, git_access, repo_base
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
    branch: str = "",
    computers_login: bool = False,
) -> str:
    """Run git.  It may push *branch* to *push_to* with *cred*, nothing else."""
    # Local work needs no login, but the computer's settings, such as filters for big files.
    local = not push_to
    with git_access(
        cred,
        push_to,
        push=bool(branch),
        only_branch=branch,
        computers_login=computers_login or local,
        local=local,
    ) as access:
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
        pushed = access.pushed()
    if proc.returncode != 0:
        raise PublishError(f"{args[0]} {args[1] if len(args) > 1 else ''}: {out}"[:2000])
    if branch and pushed is False and "Everything up-to-date" not in out:
        # A setting of the worktree sent it somewhere else.
        raise PublishError("git reported success, but nothing reached the registered repository")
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


def commit_all(
    cwd: Path, cred: ResolvedCredential, message: str, *, computers_login: bool = False
) -> str:
    """Stage and commit everything in the worktree. Returns the short sha.

    The signature of the computer, if it signs commits, goes with *computers_login*.
    """
    _run(["git", "add", "-A"], cwd=cwd, cred=cred)
    unsigned = [] if computers_login else ["-c", "commit.gpgSign=false"]
    _run(["git", *unsigned, "commit", "-m", message], cwd=cwd, cred=cred)
    return _run(["git", "rev-parse", "--short", "HEAD"], cwd=cwd, cred=cred)


def _refuse_proxy_address(cwd: Path, cred: ResolvedCredential, branch: str) -> None:
    """``git pull`` names the address it used in the merge message: ours."""
    log_new = ["git", "log", "--format=%B", f"refs/heads/{branch}", "--not", "--remotes"]
    text = _run(log_new, cwd=cwd, cred=cred)
    if ADDRESS.search(text):
        raise PublishError(
            "a merge message names a temporary local address, from `git pull`. Reword it "
            "(`git commit --amend` if it is the last commit, else `git rebase -r`), and use "
            "`git fetch` and `git merge` next time"
        )


def push_branch(
    cwd: Path,
    cred: ResolvedCredential,
    branch: str,
    repo_url: str,
    *,
    computers_login: bool = False,
) -> str:
    """Push *branch*, and nothing else, to *repo_url*, the registered address.

    Not to ``origin``: agents can edit its address, also the one only for
    pushing.  Hooks are off, they are files agents can write.  If *cred* is not for that
    address, git would go with the login of the computer, so *computers_login* has to allow it.
    """
    if not computers_login and not repo_base(repo_url, cred.host):
        raise PublishError(
            f"the git login used here is for https://{cred.host}, and this repository is not "
            "there. Only an administrator can push with the login of the computer pebble runs on"
        )
    _refuse_proxy_address(cwd, cred, branch)
    if _run(["git", "rev-parse", "--is-shallow-repository"], cwd=cwd, cred=cred) == "true":
        raise PublishError(
            "older commits are missing here, from a `git fetch --depth`. "
            "Get them first: git fetch --unshallow origin"
        )
    return _run(
        [
            "git",
            "-c",
            "core.hooksPath=/dev/null",
            "push",
            # Settings of the worktree could add these; only the branch was approved.
            "--no-follow-tags",
            "--no-recurse-submodules",
            repo_url,
            f"refs/heads/{branch}:refs/heads/{branch}",
        ],
        cwd=cwd,
        cred=cred,
        push_to=repo_url,
        branch=branch,
        computers_login=computers_login,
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
