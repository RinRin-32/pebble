"""Programs the server starts do not get the server's secrets."""

from __future__ import annotations

import ast
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from pebble.core import compose_check, protect, workspace
from pebble.core import env as env_mod
from pebble.core.git_identity import ResolvedCredential

CORE = Path(env_mod.__file__).parent
ROOT = CORE.parent.parent
SECRETS = {
    "PEBBLE_JWT_SECRET": "fake-jwt",
    "PEBBLE_SECRET_KEY": "fake-key",
    "PEBBLE_DB_URL": "postgresql://u:fake-db@h/d",
    "SOME_OTHER_URL": "postgresql://u:fake-db@h/d",
}


@pytest.fixture(autouse=True)
def _secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    for name in ("PEBBLE_GIT_TOKEN", "GITHUB_TOKEN", "PEBBLE_AGENT_ENV", "PEBBLE_COMMAND_PATH"):
        monkeypatch.delenv(name, raising=False)


def _assert_clean(text: str) -> None:
    for name in SECRETS:
        assert name not in text
    assert "fake-" not in text


#: What may make the environment of a program.  Each is tested on its own.
ENV_HELPERS = {
    "agent_cli_env",
    "command_env",
    "identity_env",
    "scrubbed_env",
}
#: Functions that start a program with the ``env`` they are given.  Their callers
#: are checked like the process start itself.
WRAPPERS = {"run_agent", "spawn", "spawn_group_leader"}
STARTS = {"run", "Popen", "call", "check_call", "check_output"}
OTHER_WAYS = re.compile(
    r"os\.(system|popen|exec\w+|spawn\w+|posix_spawnp?|fork)\(|pty\.spawn|create_subprocess_"
    r"|from subprocess import|import subprocess as"
)
#: Command line tools a person runs, and what runs in other containers.
NOT_THE_SERVER = {"deploy", "doctor.py", "eval", "optimizer.py"}


def _safe_env(node: ast.expr, function: ast.AST) -> bool:
    """Whether *node* is made by one of the helpers only."""
    if isinstance(node, ast.Call):
        name = node.func.attr if isinstance(node.func, ast.Attribute) else ast.unparse(node.func)
        if "environ" in ast.unparse(node):
            return False  # a helper that is given everything
        return name in ENV_HELPERS
    if isinstance(node, ast.Attribute) and node.attr == "env":
        # access.env, where access comes from ``with git_access(...) as access``
        access = ast.unparse(node.value)
        opened = [
            item.context_expr
            for n in ast.walk(function)
            if isinstance(n, ast.With)
            for item in n.items
            if item.optional_vars is not None and ast.unparse(item.optional_vars) == access
        ]
        # The outermost function is the module itself for code outside of any.
        arguments = getattr(function, "args", None)
        given = arguments is not None and f"{access}: GitAccess" in ast.unparse(arguments)
        return given or (
            bool(opened)
            and all(
                isinstance(o, ast.Call)
                and ast.unparse(o.func) == "git_access"
                and all(_safe_env(k.value, function) for k in o.keywords if k.arg == "base_env")
                for o in opened
            )
        )
    if isinstance(node, ast.BoolOp):
        return all(_safe_env(v, function) for v in node.values)
    if isinstance(node, ast.IfExp):
        return _safe_env(node.body, function) and _safe_env(node.orelse, function)
    if isinstance(node, ast.Dict):
        # {**helper(), "NAME": "text"}; adapters add fixed settings of a CLI.
        return all(
            isinstance(v, ast.Constant)
            if k is not None
            else _safe_env(v, function) or ast.unparse(v) == "adapter.env_overrides()"
            for k, v in zip(node.keys, node.values, strict=True)
        )
    if isinstance(node, ast.Name):
        values = [
            n.value
            for n in ast.walk(function)
            if isinstance(n, ast.Assign | ast.AnnAssign)
            and n.value is not None
            and node.id
            in {ast.unparse(t) for t in getattr(n, "targets", [getattr(n, "target", n)])}
        ]
        arguments = getattr(function, "args", None)
        given = (
            isinstance(function, ast.FunctionDef)
            and function.name in WRAPPERS
            and arguments is not None
            and node.id in {a.arg for a in [*arguments.args, *arguments.kwonlyargs]}
        )
        return (given or bool(values)) and all(_safe_env(v, function) for v in values)
    return False


def _unsafe_starts(source: str) -> list[str]:
    tree = ast.parse(source)
    parent = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    found = [m.group() for m in OTHER_WAYS.finditer(source)]
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = ast.unparse(node.func)
        start = name in {f"subprocess.{s}" for s in STARTS} or name == "StdioServerParameters"
        if not start and not (name.split(".")[-1] in WRAPPERS and "_coord_client" not in name):
            continue
        # The outermost function, so that a nested one sees its variables.
        function: ast.AST = tree
        up: ast.AST = node
        while up in parent:
            up = parent[up]
            if isinstance(up, ast.FunctionDef | ast.AsyncFunctionDef):
                function = up
        env = next((k.value for k in node.keywords if k.arg == "env"), None)
        if env is None or not _safe_env(env, function):
            found.append(f"line {node.lineno}: {name}")
    return found


def test_every_program_gets_an_environment_from_a_helper() -> None:
    package = CORE.parent
    unsafe = {
        str(path.relative_to(package)): found
        for path in sorted(package.rglob("*.py"))
        if path.relative_to(package).parts[0] not in NOT_THE_SERVER
        and (found := _unsafe_starts(path.read_text(encoding="utf-8")))
    }
    assert unsafe == {}


@pytest.mark.parametrize(
    "source",
    [
        "subprocess.run(['x'])",
        "subprocess.run(['x'], env=os.environ)",
        "subprocess.run(['x'], env=dict(os.environ))",
        "subprocess.run(['x'], env={**os.environ})",
        "def f():\n    e = dict(os.environ)\n    subprocess.Popen(['x'], env=e)",
        "def f(e):\n    subprocess.Popen(['x'], env=e)",
        "def f():\n    e = scrubbed_env()\n    e = os.environ\n    subprocess.run([], env=e)",
        "run_agent(a, env=dict(os.environ))",
        "run_agent(a, env=identity_env(cred, dict(os.environ)))",
        "with git_access(c, u, base_env=dict(os.environ)) as a:\n    run_agent(x, env=a.env)",
        "with other(c) as a:\n    run_agent(x, env=a.env)",
        "os.system('x')",
        "asyncio.create_subprocess_exec('x', env=scrubbed_env())",
        "from subprocess import run",
        "StdioServerParameters(command='x')",
    ],
)
def test_the_check_above_notices(source: str) -> None:
    assert _unsafe_starts(source)


def test_the_check_above_accepts_a_helper() -> None:
    assert _unsafe_starts("def f():\n    e = scrubbed_env()\n    subprocess.run([], env=e)") == []


def test_every_secret_the_code_reads_is_scrubbed() -> None:
    """Names are taken from the code, so a new secret cannot be forgotten."""
    package = CORE.parent
    names = {
        name
        for path in package.rglob("*.py")
        for name in re.findall(
            r"""["']((?:PEBBLE|TURNSTONE)_[A-Z_]+)["']""", path.read_text("utf-8")
        )
    }
    names |= set(re.findall(r"^\s+(PEBBLE_[A-Z_]+):", (ROOT / "compose.yaml").read_text(), re.M))
    secret = re.compile("SECRET|TOKEN|PASSW|CREDENTIAL|_KEY|DB_.*URL|DSN")
    not_secret = {"PEBBLE_DB_SSLKEY", "PEBBLE_OIDC_PASSWORD_ENABLED"}  # a path, a switch
    candidates = {n for n in names if secret.search(n)} - not_secret
    assert {"PEBBLE_SECRET_KEY", "PEBBLE_SECRET_KEYS", "PEBBLE_DB_LISTEN_URL"} <= candidates
    assert {n for n in candidates if not env_mod._is_secret(n)} == set()
    assert env_mod._is_secret("PGPASSWORD")


def test_experiment_does_not_see_secrets(tmp_path: Path) -> None:
    from pebble.core.knowledge import run_experiment

    result = run_experiment("env; echo done", cwd=tmp_path)
    assert "done" in result.output
    _assert_clean(result.output)


def test_program_started_by_a_repo_config_does_not_see_secrets(tmp_path: Path) -> None:
    from pebble.core.workspace import _git

    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\nenv > '{tmp_path}/seen'\n")
    hook.chmod(0o755)
    repo = tmp_path / "repo"
    repo.mkdir()
    _git("init", "-q", ".", cwd=repo)
    _git("config", "core.fsmonitor", str(hook), cwd=repo)
    _git("status", "--porcelain", cwd=repo)
    seen = (tmp_path / "seen").read_text()
    assert "PATH=" in seen
    _assert_clean(seen)


def test_agent_cli_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ANTHROPIC_API_KEY", "login")
    monkeypatch.setenv("MY_PROVIDER_KEY", "mine")
    monkeypatch.setenv("OTHER_API_KEY", "other")
    monkeypatch.setenv("PEBBLE_AGENT_ENV", "MY_PROVIDER_KEY, PEBBLE_JWT_SECRET")
    env = env_mod.agent_cli_env()
    assert env["ANTHROPIC_API_KEY"] == "login"
    assert env["MY_PROVIDER_KEY"] == "mine"
    assert "OTHER_API_KEY" not in env
    assert not SECRETS.keys() & env.keys()


def test_proxy_with_password_stays(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("https_proxy", "http://u:p@proxy:1")
    monkeypatch.setenv("PLAIN_URL", "http://host/a:b@c")
    monkeypatch.setenv("PIP_INDEX_URL", "https://u:p@packages/simple")
    env = env_mod.scrubbed_env()
    assert {"https_proxy", "PLAIN_URL", "PIP_INDEX_URL"} <= env.keys()


def test_command_path_comes_first_for_commands_only(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", os.pathsep.join(["/usr/bin", "/bin", "/nix/bin"]))
    monkeypatch.setenv("PEBBLE_COMMAND_PATH", "/nix/bin")
    assert env_mod.command_env()["PATH"].split(os.pathsep) == ["/nix/bin", "/usr/bin", "/bin"]
    assert env_mod.scrubbed_env()["PATH"].startswith("/usr/bin")


class TestDispatchedAgent:
    def _run(self, tmp_path: Path, env: dict[str, str] | None) -> str:
        from pebble.core.agents.base import AgentAdapter, AgentEvent
        from pebble.core.agents.runner import run_agent

        class Probe(AgentAdapter):
            name = binary = "sh"

            def build_command(self, prompt: str, **_: object) -> list[str]:
                return ["sh", "-c", "env"]

            def parse_line(self, line: str) -> list[AgentEvent]:
                return [AgentEvent(kind="text", text=line.strip())]

        result = run_agent(Probe(), "go", cwd=str(tmp_path), env=env)
        assert result.ok, result.error
        return result.final_text

    def test_no_server_secrets(self, tmp_path: Path) -> None:
        _assert_clean(self._run(tmp_path, None))

    def test_no_git_token(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        assert "instance-token" not in self._run(tmp_path, None)


def test_dispatch_from_a_chat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The whole way from the tool to the program, with a stand-in for the CLI."""
    from pebble.core import agents
    from pebble.core.agents.base import AgentAdapter, AgentEvent
    from pebble.core.session import ChatSession
    from tests.test_session import _make_session

    class Probe(AgentAdapter):
        name = binary = "sh"

        def build_command(self, prompt: str, **_: object) -> list[str]:
            return ["sh", "-c", f"(env; cat $GIT_CONFIG_GLOBAL) > '{tmp_path}/seen'; echo ok"]

        def parse_line(self, line: str) -> list[AgentEvent]:
            return [AgentEvent(kind="text", text=line.strip())]

    monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
    cred = ResolvedCredential("users-token", "github.com", "someone", "user")
    monkeypatch.setattr(ChatSession, "_publish_credential", lambda self: cred)
    monkeypatch.setattr(ChatSession, "_bound_repo_url", lambda self: "https://github.com/o/r")
    monkeypatch.setitem(agents.ADAPTERS, "sh", Probe)
    monkeypatch.setattr(ChatSession, "_workspace_cwd", lambda self: str(tmp_path))
    session = _make_session()
    item = session._prepare_dispatch_agent("c1", {"task": "go", "agent": "sh"})
    item["execute"](item)
    seen = (tmp_path / "seen").read_text()
    assert "PATH=" in seen
    _assert_clean(seen)
    assert "GIT_AUTHOR_NAME=someone" in seen and "GIT_CONFIG_GLOBAL=" in seen
    assert "instance-token" not in seen and "users-token" not in seen
    assert "insteadOf = https://github.com/o/r\n" in seen

    # A lookup that fails means no login, not the instance's.
    def broken(self: ChatSession) -> ResolvedCredential:
        raise RuntimeError("db down")

    monkeypatch.setattr(ChatSession, "_publish_credential", broken)
    item = session._prepare_dispatch_agent("c2", {"task": "go", "agent": "sh"})
    item["execute"](item)
    seen = (tmp_path / "seen").read_text()
    assert "PATH=" in seen and "GIT_CONFIG_GLOBAL=" not in seen
    assert "instance-token" not in seen


def test_no_dispatch_into_files_of_another_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from pebble.core import workspace
    from pebble.core.session import ChatSession
    from tests.test_session import _make_session

    monkeypatch.setenv("PEBBLE_WORKSPACE", str(tmp_path))
    monkeypatch.setattr(ChatSession, "_code_dispatch_denied", lambda self: "")
    monkeypatch.setattr(ChatSession, "_bound_repo_id", lambda self: "b")
    session = _make_session()
    wt = workspace.worktree_path(session.ws_id)
    wt.mkdir(parents=True)
    (wt / ".git").write_text(f"gitdir: {tmp_path}/repos/a.git/worktrees/x\n")
    item = session._prepare_dispatch_agent("c1", {"task": "go", "agent": "claude"})
    assert "another repository" in item["execute"](item)[1]


CHECK_WORKTREE = workspace.check_worktree


class TestPublishWork:
    """Only the branch on the card is pushed."""

    @pytest.fixture
    def session(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
        from pebble.core import publish, workspace
        from pebble.core.session import ChatSession
        from tests.test_session import _make_session

        self.branch, self.pushed = "pebble/x", []
        cred = ResolvedCredential("users-token", "github.com", "someone", "user")
        monkeypatch.setattr(ChatSession, "_publish_credential", lambda self: cred)
        monkeypatch.setattr(ChatSession, "_workspace_cwd", lambda self: str(tmp_path))
        monkeypatch.setattr(workspace, "default_branch", lambda _id: "main")
        monkeypatch.setattr(workspace, "check_worktree", lambda *_: None)
        self.repo = "repo-a"
        monkeypatch.setattr(ChatSession, "_bound_repo_id", lambda _s: self.repo)
        monkeypatch.setattr(
            ChatSession, "_bound_repo_url", lambda _s: f"https://github.com/o/{self.repo}"
        )
        monkeypatch.setattr(publish, "current_branch", lambda *_: self.branch)
        monkeypatch.setattr(publish, "pending_changes", lambda *_: "")
        monkeypatch.setattr(publish, "push_branch", lambda *a, **_more: self.pushed.append(a[2:]))
        return _make_session()

    def test_the_card_names_the_branch(self, session: Any) -> None:
        item = session._prepare_publish_work("c1", {"action": "push"})
        assert item["needs_approval"]
        assert "pebble/x to https://github.com/o/repo-a" in item["header"]
        item["execute"](item)
        assert self.pushed == [("pebble/x", "https://github.com/o/repo-a")]

    def test_a_branch_changed_after_the_approval(self, session: Any) -> None:
        item = session._prepare_publish_work("c1", {"action": "push"})
        self.branch = "release"
        assert "Nothing was pushed" in item["execute"](item)[1]
        assert not self.pushed

    def test_another_repository_after_the_approval(self, session: Any) -> None:
        item = session._prepare_publish_work("c1", {"action": "push"})
        self.repo = "repo-b"
        assert "Nothing was pushed" in item["execute"](item)[1]
        assert not self.pushed

    @pytest.mark.parametrize("action", ["push", "pr"])
    @pytest.mark.parametrize("when", ["before the card", "after the approval"])
    def test_files_of_another_repository(
        self,
        session: Any,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        action: str,
        when: str,
    ) -> None:
        from pebble.core import workspace

        # The real check, on a worktree of repo-b in a chat recorded for repo-a.
        monkeypatch.setattr(workspace, "check_worktree", CHECK_WORKTREE)
        monkeypatch.setattr(workspace, "workspace_root", lambda: tmp_path)
        wt = workspace.worktree_path(session.ws_id)
        gitdir = "gitdir: {}/worktrees/x\n"
        wt.mkdir(parents=True)
        (wt / ".git").write_text(gitdir.format(workspace.mirror_path("repo-b")))
        if when == "before the card":
            item = session._prepare_publish_work("c1", {"action": action})
            assert "another repository" in item["error"] and "execute" not in item
        else:
            with monkeypatch.context() as m:
                m.setattr(workspace, "check_worktree", lambda *_: None)
                item = session._prepare_publish_work("c1", {"action": action})
            assert "another repository" in item["execute"](item)[1]
        assert not self.pushed

    def test_an_unknown_repository(self, session: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(type(session), "_bound_repo_url", lambda _s: "")
        assert "not registered" in session._prepare_publish_work("c1", {"action": "push"})["error"]

    @pytest.mark.parametrize("branch", ["main", "HEAD"])
    def test_not_the_default_branch(self, session: Any, branch: str) -> None:
        self.branch = branch
        assert "not pushed" in session._prepare_publish_work("c1", {"action": "pr"})["error"]


def test_filter_helper_does_not_import_from_the_working_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import re

    from pebble.core.background_shells import _filter_lines_bounded

    (tmp_path / "json.py").write_text("raise SystemExit(3)\n")
    monkeypatch.chdir(tmp_path)
    assert _filter_lines_bounded(re.compile("b"), ["a", "b"], "s") == ["b"]


@pytest.mark.skipif(
    sys.platform != "linux" or os.geteuid() == 0, reason="needs Linux and a normal user"
)
def test_environment_of_a_protected_process_is_unreadable() -> None:
    code = (
        "import sys; from pebble.core.protect import protect_process as p\n"
        "assert '{}' == 'open' or p()\nprint('ready', flush=True); sys.stdin.read()"
    )
    for state in ("open", "protected"):
        proc = subprocess.Popen(
            [sys.executable, "-c", code.format(state)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )
        try:
            assert proc.stdout is not None and proc.stdout.readline() == b"ready\n"
            environ = Path(f"/proc/{proc.pid}/environ")
            if state == "open":
                assert b"fake-jwt" in environ.read_bytes()
            else:
                with pytest.raises(PermissionError):
                    environ.read_bytes()
        finally:
            proc.communicate(b"")


@pytest.mark.parametrize("module", ["server.py", "console/server.py", "channels/cli.py"])
def test_servers_protect_themselves_first(module: str) -> None:
    source = (CORE.parent / module).read_text(encoding="utf-8")
    body = source[source.index("def main() -> None:") :]
    assert 0 < body.index("protect_process()\n") < body.index("parse_args()")


def _without_comments(name: str) -> str:
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    return "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))


@pytest.mark.parametrize("name", ["compose.yaml", "pebble/deploy/compose.yaml"])
def test_compose_does_not_show_secrets(name: str) -> None:
    text = _without_comments(name)
    assert compose_check.exposing_lines(text) == []
    assert "exec pebble-server" in text and "exec pebble-channel" in text
    checks = [part.split("interval:")[0] for part in text.split("test:")[1:]]
    ours = [c for c in checks if "healthcheck.py" in c]
    assert len(ours) == 2
    for check in ours:
        assert re.match(r"\s+- CMD\n\s+- /usr/local/bin/cleanenv\n\s+- -i\n", check)
        assert "- -I\n" in check


def test_old_compose_files_are_noticed() -> None:
    old = """
        pebble-server
        --api-key "$${OPENAI_API_KEY}"
      test: ["CMD", "python", "/usr/local/bin/healthcheck.py", "http://127.0.0.1:8080/health"]
    """
    assert len(compose_check.exposing_lines(old)) == 3


def test_image() -> None:
    text = _without_comments("Dockerfile")
    assert 'ENTRYPOINT ["/usr/bin/tini", "--", "/usr/local/bin/entrypoint.sh"]' in text
    assert "chmod 0711 /usr/bin/tini" in text
    assert "-m 0711 /usr/bin/env /usr/local/bin/cleanenv" in text
    # The mode does not hide what Docker itself starts, the capability does.
    for program in ("/usr/bin/tini", "/usr/local/bin/cleanenv"):
        assert f"setcap cap_net_bind_service+p {program}" in text
    # What commands can write to comes last for the server, first for them.
    nix = "/nix/var/nix/profiles/default/bin"
    assert f'PATH="${{PATH}}:{nix}"' in text and f"{nix}:${{PATH}}" not in text
    assert f'PEBBLE_COMMAND_PATH="{nix}"' in text


def test_entrypoint() -> None:
    text = _without_comments("docker/entrypoint.sh")
    assert "/app/.venv/bin/python -P -m pebble.core.storage._migrate" in text
    assert text.rstrip().endswith('exec "$@"')
    assert "PEBBLE_TLS_PEM_DIR" in text and "/run/pebble/tls-pem-dir" in text


def _process(proc: Path, pid: str, parent: str, cmdline: bytes, environ: bytes) -> None:
    (proc / pid).mkdir()
    (proc / pid / "cmdline").write_bytes(cmdline)
    (proc / pid / "stat").write_text(f"{pid} (a) b) S {parent} 1 1")
    (proc / pid / "environ").write_bytes(environ)


def test_exposed_secrets_are_found_but_not_shown(tmp_path: Path) -> None:
    secret = b"PATH=/bin\0PEBBLE_JWT_SECRET=fake-jwt\0"
    _process(tmp_path, "900001", "0", b"/usr/bin/tini\0--\0", b"PATH=/bin\0")
    _process(tmp_path, "900002", "900001", b"sh\0-c\0x\0", secret)
    server = b"python\0/bin/pebble-server\0--api-key\0fake-api\0"
    _process(tmp_path, "900003", "900002", server, b"PATH=/bin\0")
    _process(tmp_path, "900004", "900003", b"mcp-thing\0", b"THING_TOKEN=fake-thing\0")
    _process(tmp_path, "900005", "900003", b"rg\0x\0", b"PATH=/bin\0OPENAI_API_KEY=\0")
    _process(tmp_path, "900006", "0", b"bash\0", secret)
    _process(tmp_path, "900008", "900006", b"sleep\0", secret)
    _process(tmp_path, "900009", "900004", b"node\0", secret)
    (tmp_path / "900007").mkdir()  # not readable, or gone
    found = protect.exposed_secrets(tmp_path)
    text = " ".join(f.what for f in found)
    assert "fake-" not in text
    assert {f.what.split()[1]: f.tool for f in found} == {
        "900002": False,  # the shell of an old compose file
        "900003": False,
        "900004": True,
        "900006": False,  # docker exec
        "900008": False,
        "900009": True,
    }


@pytest.mark.parametrize("tool", [True, False])
def test_preflight_only_warns_about_exposed_secrets(
    monkeypatch: pytest.MonkeyPatch, tool: bool
) -> None:
    from pebble.core import preflight

    monkeypatch.setattr(protect, "exposed_secrets", lambda: [protect.Exposed("process 7", tool)])
    check = preflight._check_exposed_secrets()
    assert not check.ok and check.severity == preflight.SEVERITY_OPTIONAL
    assert ("compose file" in check.fix) is not tool
    assert ("MCP server" in check.fix) is tool


class TestLoginMounts:
    @pytest.mark.parametrize(
        "line",
        [
            "- ${HOME}/.claude:/home/turnstone/.claude",
            "- ${HOME:-/root}/.claude.json:/home/turnstone/.claude.json:rw",
            '- "~/.codex:/home/turnstone/.codex"  # login',
            "- /home/me/.config/opencode/:/home/turnstone/.config/opencode:rw,z",
        ],
    )
    def test_own_folder_is_found(self, line: str) -> None:
        assert len(compose_check.in_compose(f"    volumes:\n      {line}\n")) == 1

    @pytest.mark.parametrize(
        "line",
        [
            "- ${HOME}/.pebble-claude:/home/turnstone/.claude",
            "- ${HOME}/.claude:/home/turnstone/.claude:ro",
            "# - ${HOME}/.claude:/home/turnstone/.claude",
            "- ${HOME}/.local/share/opencode/auth.json:/home/turnstone/.local/share/opencode/auth.json:ro",
            "- nix-store:/nix",
        ],
    )
    def test_others_are_not(self, line: str) -> None:
        assert compose_check.in_compose(f"      {line}\n") == []

    def test_the_example_is_fine(self) -> None:
        text = (ROOT / "compose.override.yaml.example").read_text(encoding="utf-8")
        assert compose_check.in_compose(text) == []

    def test_mountinfo(self) -> None:
        def line(source: str, target: str, mode: str) -> str:
            return f"36 35 8:1 {source} {target} {mode},relatime shared:1 - ext4 /dev/sda1 rw\n"

        home = "/home/turnstone/.claude"
        assert compose_check.in_mountinfo(line("/home/me/.claude", home, "rw")) == [home]
        assert compose_check.in_mountinfo(line("/home/me/.claude", home, "ro")) == []
        assert compose_check.in_mountinfo(line("/home/me/.pebble-claude", home, "rw")) == []

    def test_doctor_reads_the_override_file(self, tmp_path: Path) -> None:
        base = tmp_path / "compose.yaml"
        base.write_text("services: {}\n")
        override = tmp_path / "compose.override.yaml"
        override.write_text("- ${HOME}/.claude:/home/turnstone/.claude\n")
        assert compose_check.compose_files_with_overrides([base]) == [base, override]
