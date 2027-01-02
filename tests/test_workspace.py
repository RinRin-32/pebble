"""Tests for per-workstream git worktrees (turnstone/core/workspace.py).

Uses a real git repo on disk — the module is a thin, security-sensitive shell
over ``git``, so mocking the subprocess would test nothing that matters.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from pebble.core import workspace


def _run(*args: str, cwd: Path) -> None:
    subprocess.run(args, cwd=str(cwd), check=True, capture_output=True)


def _out(*args: str, cwd: Path) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _folders_as_addresses(monkeypatch: pytest.MonkeyPatch) -> None:
    """The repositories here are folders, which pebble itself refuses."""
    monkeypatch.setattr(workspace, "is_repo_address", lambda url: not url.startswith("-"))


@pytest.fixture
def origin(tmp_path: Path) -> Path:
    """A tiny upstream repo to mirror."""
    src = tmp_path / "origin"
    src.mkdir()
    _run("git", "init", "-q", "-b", "main", cwd=src)
    _run("git", "config", "user.email", "t@t", cwd=src)
    _run("git", "config", "user.name", "t", cwd=src)
    (src / "calc.py").write_text("def add(a, b):\n    return a + b\n")
    _run("git", "add", "-A", cwd=src)
    _run("git", "commit", "-qm", "init", cwd=src)
    return src


@pytest.fixture(autouse=True)
def _workspace_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path / "workspace"))


class TestIdValidation:
    @pytest.mark.parametrize("bad", ["../escape", "a/b", "", ".", "x" * 200, "-flag"])
    def test_rejects_unsafe_ids(self, bad: str) -> None:
        with pytest.raises(workspace.WorkspaceError):
            workspace.worktree_path(bad)

    def test_rejects_flag_like_url(self) -> None:
        with pytest.raises(workspace.WorkspaceError):
            workspace.ensure_mirror("repo1", "--upload-pack=evil")

    def test_paths_stay_under_root(self) -> None:
        root = workspace.workspace_root().resolve()
        assert str(workspace.worktree_path("ws1").resolve()).startswith(str(root))
        assert str(workspace.mirror_path("repo1").resolve()).startswith(str(root))


class TestMirrorAndWorktree:
    def test_clone_then_fetch_is_idempotent(self, origin: Path) -> None:
        p1 = workspace.ensure_mirror("repo1", str(origin))
        assert p1.exists()
        p2 = workspace.ensure_mirror("repo1", str(origin))  # second call fetches
        assert p1 == p2

    def test_create_worktree_checks_out_files(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "ws0001")
        assert info.path.is_dir()
        assert (info.path / "calc.py").read_text().startswith("def add")
        assert info.branch == "pebble/ws0001"

    def test_worktree_requires_mirror(self) -> None:
        with pytest.raises(workspace.WorkspaceError):
            workspace.create_worktree("nope", "ws0002")

    def test_two_workstreams_are_isolated(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        a = workspace.create_worktree("repo1", "wsaaa")
        b = workspace.create_worktree("repo1", "wsbbb")
        assert a.path != b.path
        (a.path / "calc.py").write_text("changed by A\n")
        # B must not see A's edit — the whole point of per-workstream trees.
        assert (b.path / "calc.py").read_text().startswith("def add")

    def test_create_is_reentrant(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        first = workspace.create_worktree("repo1", "wsre")
        (first.path / "wip.txt").write_text("in progress\n")
        again = workspace.create_worktree("repo1", "wsre")
        # A reactivated workstream keeps its in-progress edits.
        assert (again.path / "wip.txt").exists()


class TestDiff:
    def test_diff_includes_modifications(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsdiff")
        (info.path / "calc.py").write_text("def add(a, b):\n    return a + b + 1\n")
        diff = workspace.worktree_diff("wsdiff")
        assert "calc.py" in diff and "+    return a + b + 1" in diff

    def test_diff_includes_new_files(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsnew")
        (info.path / "brand_new.py").write_text("x = 1\n")
        diff = workspace.worktree_diff("wsnew")
        # Untracked files must appear or a dispatch that adds a module looks
        # like it did nothing.
        assert "brand_new.py" in diff

    def test_diff_truncates(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsbig")
        (info.path / "big.txt").write_text("line\n" * 50_000)
        diff = workspace.worktree_diff("wsbig", max_bytes=1000)
        assert "truncated" in diff and len(diff) < 1500

    def test_stat_summary(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsstat")
        (info.path / "calc.py").write_text("changed\n")
        assert "calc.py" in workspace.worktree_stat("wsstat")

    def test_stat_includes_new_files(self, origin: Path) -> None:
        # A dispatch that only CREATES files (a .gitignore, a new module) must
        # not report an empty summary and read as having done nothing.
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsstatnew")
        (info.path / ".gitignore").write_text("__pycache__/\n")
        assert ".gitignore" in workspace.worktree_stat("wsstatnew")

    def test_diff_without_worktree_errors(self) -> None:
        with pytest.raises(workspace.WorkspaceError):
            workspace.worktree_diff("ghostws")


class TestResolveCwdAndRemoval:
    def test_resolve_cwd_none_when_unbound(self) -> None:
        # Legacy sessions have no worktree and must keep working.
        assert workspace.resolve_cwd("nosuchws") is None
        assert workspace.resolve_cwd("") is None
        assert workspace.resolve_cwd("../evil") is None

    def test_resolve_cwd_returns_path(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wscwd")
        assert workspace.resolve_cwd("wscwd") == str(info.path)

    def test_remove_worktree(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsrm")
        assert workspace.remove_worktree("repo1", "wsrm") is True
        assert not info.path.exists()
        assert workspace.remove_worktree("repo1", "wsrm") is False


class TestLocalExcludes:
    """A dispatched agent that RUNS the code it wrote must not pollute the diff."""

    def test_build_artifacts_excluded(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsexcl")
        (info.path / "__pycache__").mkdir()
        (info.path / "__pycache__" / "calc.cpython-312.pyc").write_bytes(b"\x00fake")
        (info.path / "node_modules").mkdir()
        (info.path / "node_modules" / "x.js").write_text("1")
        # Turnstone's own code-graph index lives in the worktree and must not
        # appear in a review diff — it did, on the first repo that used it.
        (info.path / ".codegraph").mkdir()
        (info.path / ".codegraph" / "codegraph.db").write_bytes(b"\x00")
        (info.path / "real_change.py").write_text("x = 1\n")
        diff = workspace.worktree_diff("wsexcl")
        assert "real_change.py" in diff
        assert "__pycache__" not in diff
        assert "node_modules" not in diff
        assert ".codegraph" not in diff

    def test_repo_gitignore_untouched(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsgi")
        # Excludes live in the worktree's private admin dir, not tracked files.
        assert not (info.path / ".gitignore").exists()


class TestConcurrency:
    """Two Discord users dispatching on the same repo at the same moment.

    Regression: concurrent ``git worktree add`` raced on the mirror's
    config.lock ("could not lock config file"), found by an 8-way stress run.
    """

    def test_concurrent_worktree_creation(self, origin: Path) -> None:
        import concurrent.futures as cf

        workspace.ensure_mirror("repo1", str(origin))

        def mk(i: int) -> str:
            info = workspace.create_worktree("repo1", f"wsrace{i:03d}")
            (info.path / f"marker_{i}.txt").write_text(str(i))
            return str(info.path)

        with cf.ThreadPoolExecutor(max_workers=8) as ex:
            paths = list(ex.map(mk, range(8)))
        assert len(set(paths)) == 8

    def test_concurrent_same_ws_id_is_safe(self, origin: Path) -> None:
        import concurrent.futures as cf

        workspace.ensure_mirror("repo1", str(origin))
        with cf.ThreadPoolExecutor(max_workers=4) as ex:
            infos = list(ex.map(lambda _: workspace.create_worktree("repo1", "wsdupe"), range(4)))
        # All four callers converge on one worktree rather than clobbering.
        assert len({str(i.path) for i in infos}) == 1

    def test_no_cross_contamination(self, origin: Path) -> None:
        import concurrent.futures as cf

        workspace.ensure_mirror("repo1", str(origin))

        def mk(i: int) -> set[str]:
            info = workspace.create_worktree("repo1", f"wsiso{i:03d}")
            (info.path / f"only_{i}.txt").write_text("x")
            return {f.name for f in info.path.iterdir() if f.is_file()}

        with cf.ThreadPoolExecutor(max_workers=6) as ex:
            listings = list(ex.map(mk, range(6)))
        for i, files in enumerate(listings):
            assert f"only_{i}.txt" in files
            assert not files & {f"only_{j}.txt" for j in range(6) if j != i}


class TestBaseRefFallback:
    """A registered default_branch can disagree with the remote's real HEAD."""

    def test_default_branch_reads_mirror_head(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        assert workspace.default_branch("repo1") == "main"

    def test_bad_base_ref_falls_back(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        # 'master' does not exist here (the fixture uses 'main'); rather than
        # failing with "invalid reference", fall back to the mirror's HEAD.
        info = workspace.create_worktree("repo1", "wsfallback", base_ref="master")
        assert (info.path / "calc.py").is_file()

    def test_default_branch_missing_mirror(self) -> None:
        assert workspace.default_branch("nosuchrepo") == ""


class TestRefreshKeepsLocalWork:
    def _new_commit(self, origin: Path) -> str:
        _run("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "n", "--allow-empty",
             cwd=origin)  # fmt: skip
        return _out("rev-parse", "HEAD", cwd=origin)

    @pytest.mark.parametrize("old_mirror", [False, True])
    def test_unpublished_branches_survive(self, origin: Path, old_mirror: bool) -> None:
        if old_mirror:  # as made before branches were kept apart
            path = workspace.mirror_path("r1")
            path.parent.mkdir(parents=True)
            _run("git", "clone", "-q", "--mirror", str(origin), str(path), cwd=origin)
        else:
            workspace.ensure_mirror("r1", str(origin))
        wt = workspace.create_worktree("r1", "ws-a").path
        _run("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "work", "--allow-empty",
             cwd=wt)  # fmt: skip
        work = _out("rev-parse", "HEAD", cwd=wt)
        newest = self._new_commit(origin)
        workspace.ensure_mirror("r1", str(origin))
        assert _out("rev-parse", "HEAD", cwd=wt) == work
        # Another chat starts from the newest state, and the first can get it.
        other = workspace.create_worktree("r1", "ws-b", base_ref="main").path
        assert _out("rev-parse", "HEAD", cwd=other) == newest
        assert _out("rev-parse", "origin/main", cwd=wt) == newest

    def test_refresh_works_after_the_branch_was_published(self, origin: Path) -> None:
        workspace.ensure_mirror("r1", str(origin))
        info = workspace.create_worktree("r1", "ws-a")
        _run("git", "push", "-q", str(origin), info.branch, cwd=info.path)
        newest = self._new_commit(origin)
        notes: list[str] = []
        workspace.ensure_mirror("r1", str(origin), notes)
        assert notes == []
        assert _out("rev-parse", "origin/main", cwd=info.path) == newest


def _commit(message: str, cwd: Path) -> str:
    who = ("-c", "user.name=t", "-c", "user.email=t@t")
    _run("git", *who, "commit", "-qm", message, "--allow-empty", cwd=cwd)
    return _out("rev-parse", "HEAD", cwd=cwd)


def _old_mirror(origin: Path, repo_id: str) -> None:
    path = workspace.mirror_path(repo_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _run("git", "clone", "-q", "--mirror", str(origin), str(path), cwd=origin)


class TestOldMirrors:
    def _bare(self, origin: Path, tmp_path: Path) -> Path:
        remote = tmp_path / "remote.git"
        _run("git", "clone", "-q", "--bare", str(origin), str(remote), cwd=tmp_path)
        return remote

    @pytest.mark.parametrize("when", ["at the start", "before a dispatch"])
    def test_a_plain_push_leaves_the_remote_alone(
        self, origin: Path, tmp_path: Path, when: str
    ) -> None:
        remote = self._bare(origin, tmp_path)
        _old_mirror(remote, "r1")
        wt = workspace.create_worktree("r1", "ws-a").path
        _commit("work", wt)
        # Meanwhile somebody else pushes a branch.
        _run("git", "branch", "theirs", "main", cwd=remote)
        before = _out("for-each-ref", cwd=remote)
        if when == "at the start":
            workspace.separate_all_mirrors()
        else:
            workspace.check_worktree("r1", "ws-a")
        subprocess.run(["git", "push"], cwd=wt, capture_output=True)
        assert _out("for-each-ref", cwd=remote) == before

    def test_one_broken_mirror_does_not_stop_the_others(self, origin: Path) -> None:
        workspace.mirror_path("a-broken").mkdir(parents=True)
        _old_mirror(origin, "r1")
        workspace.separate_all_mirrors()
        config = _out("config", "remote.origin.mirror", cwd=workspace.mirror_path("r1"))
        assert config == "false"

    def test_the_next_fetch_converts_it(self, origin: Path) -> None:
        _old_mirror(origin, "r1")
        workspace.ensure_mirror("r1", str(origin))
        assert _out("config", "remote.origin.mirror", cwd=workspace.mirror_path("r1")) == "false"

    def test_the_server_does_it_at_the_start(self) -> None:
        from pebble import server

        source = Path(server.__file__).read_text("utf-8")
        start = source.index("async def _lifespan(")
        assert "to_thread(separate_all_mirrors)" in source[start : source.index("    yield", start)]


class TestWhichRepository:
    def test_files_of_one_repository_are_not_bound_to_another(self, origin: Path) -> None:
        for repo in ("a", "b"):
            workspace.ensure_mirror(repo, str(origin))
        workspace.create_worktree("a", "ws-1")
        with pytest.raises(workspace.WorkspaceError, match="another repository"):
            workspace.create_worktree("b", "ws-1")
        # A chat recorded for the wrong one by an older version.
        with pytest.raises(workspace.WorkspaceError, match="another repository"):
            workspace.check_worktree("b", "ws-1")
        workspace.check_worktree("a", "ws-1")
        assert workspace.create_worktree("a", "ws-1").note == ""

    def test_a_folder_that_is_no_worktree(self, origin: Path) -> None:
        workspace.ensure_mirror("a", str(origin))
        workspace.worktree_path("ws-1").mkdir(parents=True)
        with pytest.raises(workspace.WorkspaceError, match="another repository"):
            workspace.check_worktree("a", "ws-1")


class TestBranchesWithWork:
    def test_a_new_worktree_continues_from_an_existing_branch(self, origin: Path) -> None:
        import shutil

        workspace.ensure_mirror("r1", str(origin))
        info = workspace.create_worktree("r1", "ws-a")
        work = _commit("not pushed", info.path)
        shutil.rmtree(info.path)
        again = workspace.create_worktree("r1", "ws-a")
        assert _out("rev-parse", "HEAD", cwd=again.path) == work
        assert info.branch in again.note and not info.note

    @pytest.mark.parametrize("inside", [True, False])
    def test_a_lost_branch_is_said_with_the_way_back(self, origin: Path, inside: bool) -> None:
        workspace.ensure_mirror("r1", str(origin))
        info = workspace.create_worktree("r1", "ws-a")
        work = _commit("work", info.path)
        where = info.path if inside else workspace.mirror_path("r1")
        _run("git", "update-ref", "-d", f"refs/heads/{info.branch}", cwd=where)
        note = workspace.create_worktree("r1", "ws-a").note
        with pytest.raises(workspace.WorkspaceError, match="is gone") as err:
            workspace.check_worktree("r1", "ws-a")
        assert note == str(err.value) and info.branch in note
        _run(*note.split("commits: ")[1].split(), cwd=info.path)
        assert _out("rev-parse", "HEAD", cwd=info.path) == work
        workspace.check_worktree("r1", "ws-a")


class TestReaping:
    """Worktrees were never removed, so every bind leaked one forever.

    Reaping must not become data loss: an unreviewed diff is a result, not
    garbage.
    """

    def test_clean_worktree_is_reaped(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsclean")
        ok, detail = workspace.reap_worktree("repo1", "wsclean")
        assert ok is True and detail == "removed"
        assert not info.path.exists()

    def test_dirty_worktree_survives(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsdirty")
        (info.path / "calc.py").write_text("unreviewed agent work\n")
        ok, detail = workspace.reap_worktree("repo1", "wsdirty")
        assert ok is False and "uncommitted" in detail
        assert info.path.exists(), "an unreviewed diff must not be deleted"

    def test_force_reaps_dirty(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsforce")
        (info.path / "calc.py").write_text("changed\n")
        ok, _ = workspace.reap_worktree("repo1", "wsforce", force=True)
        assert ok is True and not info.path.exists()

    def test_untracked_file_counts_as_dirty(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsuntracked")
        (info.path / "brand_new.py").write_text("x = 1\n")
        # A newly created module is exactly the kind of result worth keeping.
        assert workspace.is_dirty("wsuntracked") is True
        assert workspace.reap_worktree("repo1", "wsuntracked")[0] is False

    def test_missing_worktree(self) -> None:
        assert workspace.reap_worktree("repo1", "ghost") == (False, "no worktree")

    def test_orphans_reaped_active_kept(self, origin: Path) -> None:
        workspace.ensure_mirror("repo1", str(origin))
        live = workspace.create_worktree("repo1", "wslive")
        workspace.create_worktree("repo1", "wsdead")
        results = dict(workspace.reap_orphaned_worktrees({"wslive"}))
        assert results.get("wsdead") == "removed"
        assert "wslive" not in results
        assert live.path.exists(), "an active workstream's tree must survive GC"

    def test_repo_recovered_from_git_metadata(self, origin: Path) -> None:
        # Recovering the repo from the worktree itself means GC still works for
        # workstreams whose database rows are gone.
        workspace.ensure_mirror("repo1", str(origin))
        info = workspace.create_worktree("repo1", "wsmeta")
        assert workspace._repo_of_worktree(info.path) == "repo1"


class TestActingUserCredential:
    """Git runs as whoever asked for the work.

    Cloning a private repo needs the same credential that pushes it. Until
    this existed only the push path resolved one, so a user could link a
    working token, watch publish_work use it, and still have bind_repo fail
    with "could not read Username" on a repo that token can plainly see.
    """

    def test_no_user_falls_back_to_the_instance_env(self) -> None:
        from pebble.core.workspace import _git_cred, acting_user

        with acting_user("", computers_login=True):  # at the machine itself
            assert _git_cred.get() is None  # _git() then uses the instance's

    def test_context_is_reset_afterwards(self, monkeypatch: pytest.MonkeyPatch) -> None:
        # Leaking one caller's credential into the next operation would push
        # with the wrong identity.
        from pebble.core.workspace import _git_cred, acting_user

        class _Store:
            def list_user_capabilities(self, user_id: str) -> list[str]:
                return []

            def get_user_git_credential(self, user_id: str) -> dict[str, object] | None:
                return None

        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        with acting_user("u1", _Store()):
            pass
        assert _git_cred.get() is None

    def test_unresolvable_user_does_not_raise(self) -> None:
        # A storage failure must not take down every git operation. It no
        # longer falls back to the instance credential, though — see
        # TestNoSilentInstanceFallback.
        from pebble.core.workspace import acting_user

        class _Broken:
            def get_user_git_credential(self, user_id: str) -> dict[str, object] | None:
                raise RuntimeError("db down")

            def list_user_capabilities(self, user_id: str) -> list[str]:
                raise RuntimeError("db down")

        with acting_user("u1", _Broken()):
            pass  # no exception


class _NoCredStore:
    """A user who has linked nothing and holds no capability."""

    def list_user_capabilities(self, user_id: str) -> list[str]:
        return []

    def get_user_git_credential(self, user_id: str) -> dict[str, object] | None:
        return None


class TestNoSilentInstanceFallback:
    """A user with no linked credential does not push as the instance.

    `resolve_for_user` already enforces this correctly through the `code_push`
    capability. The bug was underneath it: when resolution produced nothing,
    the ContextVar was left empty and `_git()` used the instance's token,
    without knowing who is asking. On a
    node holding PEBBLE_GIT_TOKEN the push then succeeded as the bot — no
    error, an audit trail naming the bot, and a console saying the user
    dispatched it.
    """

    def test_the_credential_is_empty_not_merely_unset(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pebble.core.workspace import _git_cred, acting_user

        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        with acting_user("u1", _NoCredStore()):
            cred = _git_cred.get()
            assert cred is not None, "an empty ContextVar means the instance's token"
            assert not cred.ok

    def test_git_still_runs_so_public_repos_still_clone(
        self, origin: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pebble.core.workspace import acting_user

        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        with acting_user("u1", _NoCredStore()):
            assert workspace.ensure_mirror("public", str(origin)).is_dir()

    def test_the_reason_is_recorded_for_the_error_message(self) -> None:
        # All three no-credential outcomes exit 128 with different stderr, so
        # the message has to come from us rather than from git.
        from pebble.core.workspace import _git_denied, acting_user

        with acting_user("u1", _NoCredStore()):
            assert "no git credential linked" in _git_denied.get()
        assert _git_denied.get() == ""  # and does not leak out of the block

    def test_a_resolve_fault_is_reported_as_a_fault_not_an_absence(self) -> None:
        # "Nothing linked" is a settings problem the user can fix; "the
        # database is down" is not. Collapsing them sends someone to link a
        # token they already linked.
        from pebble.core.workspace import _git_denied, acting_user

        class _Broken:
            def get_user_git_credential(self, user_id: str) -> dict[str, object] | None:
                raise RuntimeError("db down")

            def list_user_capabilities(self, user_id: str) -> list[str]:
                raise RuntimeError("db down")

        with acting_user("u1", _Broken()):
            assert "could not resolve" in _git_denied.get()

    def test_a_failed_lookup_does_not_become_the_instance(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from pebble.core.workspace import _git_cred, acting_user

        def broken(*_: object, **__: object) -> None:
            raise RuntimeError("db down")

        monkeypatch.setattr("pebble.core.git_identity.resolve_for_user", broken)
        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        with acting_user("u1", _NoCredStore()):
            cred = _git_cred.get()
            assert cred is not None and not cred.ok

    def test_a_resolved_credential_leaves_no_denial(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from pebble.core.workspace import _git_denied, acting_user

        class _Store(_NoCredStore):
            def get_user_git_credential(self, user_id: str) -> dict[str, object] | None:
                return {"token_ct": "ct", "host": "github.com", "login": "rin"}

        monkeypatch.setattr("pebble.core.secret_cipher.decrypt", lambda _ct: "user-token")
        with acting_user("u1", _Store()):
            assert _git_denied.get() == ""
