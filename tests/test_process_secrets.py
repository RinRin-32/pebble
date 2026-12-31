"""Programs the server starts do not get the server's secrets."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from pebble.core import env as env_mod
from pebble.core import git_identity as gi
from pebble.core import login_mounts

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


def test_every_process_start_in_core_chooses_its_environment() -> None:
    """Without ``env=`` a program inherits everything the server has."""
    missing = []
    for path in sorted(CORE.rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and isinstance(node.func.value, ast.Name)
                and node.func.value.id == "subprocess"
                and node.func.attr in {"run", "Popen", "call", "check_call", "check_output"}
                and not any(k.arg == "env" for k in node.keywords)
            ):
                missing.append(f"{path.relative_to(CORE)}:{node.lineno}")
    assert missing == []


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
    env = env_mod.scrubbed_env()
    assert "https_proxy" in env and "PLAIN_URL" in env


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

    def test_the_persons_token_is_not_replaced_by_the_instances(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        cred = gi.ResolvedCredential("users-token", "github.com", "someone", "user")
        out = self._run(tmp_path, gi.env_for_credential(cred, env_mod.agent_cli_env()))
        assert "PEBBLE_GIT_TOKEN=users-token" in out
        assert "instance-token" not in out

    def test_nobodys_token_means_no_token(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("PEBBLE_GIT_TOKEN", "instance-token")
        cred = gi.ResolvedCredential("", "github.com", "", "none")
        out = self._run(tmp_path, gi.env_for_credential(cred, env_mod.agent_cli_env()))
        assert "instance-token" not in out


def test_askpass_does_not_use_a_folder_somebody_else_made(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(gi.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(gi, "_askpass_cache", None)
    planted = tmp_path / "pebble-git"
    planted.mkdir()
    path = gi._askpass_path()
    assert path is not None and planted not in Path(path).parents
    assert Path(path).parent.stat().st_mode & 0o777 == 0o700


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


@pytest.mark.parametrize("name", ["compose.yaml", "pebble/deploy/compose.yaml"])
def test_compose_keeps_the_api_key_off_the_command_line(name: str) -> None:
    lines = (ROOT / name).read_text(encoding="utf-8").splitlines()
    text = "\n".join(ln for ln in lines if not ln.lstrip().startswith("#"))
    assert "--api-key" not in text
    # Without exec, a shell with the whole environment stays as process 1.
    assert "exec pebble-server" in text and "exec pebble-channel" in text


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
        assert len(login_mounts.in_compose(f"    volumes:\n      {line}\n")) == 1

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
        assert login_mounts.in_compose(f"      {line}\n") == []

    def test_the_example_is_fine(self) -> None:
        text = (ROOT / "compose.override.yaml.example").read_text(encoding="utf-8")
        assert login_mounts.in_compose(text) == []

    def test_mountinfo(self) -> None:
        def line(source: str, target: str, mode: str) -> str:
            return f"36 35 8:1 {source} {target} {mode},relatime shared:1 - ext4 /dev/sda1 rw\n"

        home = "/home/turnstone/.claude"
        assert login_mounts.in_mountinfo(line("/home/me/.claude", home, "rw")) == [home]
        assert login_mounts.in_mountinfo(line("/home/me/.claude", home, "ro")) == []
        assert login_mounts.in_mountinfo(line("/home/me/.pebble-claude", home, "rw")) == []

    def test_doctor_reads_the_override_file(self, tmp_path: Path) -> None:
        base = tmp_path / "compose.yaml"
        base.write_text("services: {}\n")
        override = tmp_path / "compose.override.yaml"
        override.write_text("- ${HOME}/.claude:/home/turnstone/.claude\n")
        assert login_mounts.compose_files_with_overrides([base]) == [base, override]
