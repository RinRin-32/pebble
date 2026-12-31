"""What always asks a person in Auto, whatever the judge says.

Key and login files, sending things out, ``git push``, pebble's own data, and
scripts the judge cannot see whole.  See docs/auto-approve.md.

**A floor, not a promise.**  It reads the text of a call, and there are other
ways to write the same command.  When in doubt it asks.
"""

from __future__ import annotations

import os
import re
import shlex
from pathlib import Path
from typing import Any

import pebble
from pebble.core.browser import carries_data, search_carries_data

# ---------------------------------------------------------------------------
# Words in a call
# ---------------------------------------------------------------------------

_END = r"(?=$|[\s'\"|;&)>:,])"

_KEYS = re.compile(
    r"(?<![\w)\]])\.(?:ssh|gnupg|aws|azure|kube|docker|netrc|pgpass|npmrc|pypirc"
    r"|git-credentials|password-store|mozilla)\b"
    r"|(?<![\w)\]])\.env(?!\w|\.(?:example|sample|template)\b)|\w\.env" + _END + r"|\.config/gh\b"
    r"|\bid_(?:rsa|dsa|ecdsa|ed25519)|\w\.(?:pem|key|p12|pfx|kdbx|keychain(?:-db)?)"
    + _END
    + r"|\bcredentials?(?:\.\w+)?"
    + _END
    + r"|\bsecrets?\.(?:ya?ml|json|toml|txt)\b|/run/secrets\b"
    r"|[/_.~-]tokens?(?:\.(?:txt|json|ya?ml))?" + _END + r"|/auth\.json\b"
    r"|\bgit\s+credential|\bgh\s+auth\b|/etc/(?:shadow|sudoers|ssl/private)"
    r"|Library/(?:Keychains|Cookies|Safari)|\bsecurity\s+(?:find|dump|export|unlock)-"
    r"|\bLogin Data\b|\bCookies\b|\blogins\.json|\bkey[34]\.db|\bcookies\.sqlite"
    r"|google-chrome|Google/Chrome|\bchromium/|Firefox/Profiles|BraveSoftware",
    re.IGNORECASE,
)

# A program and what may follow it on its line.  Two steps instead of one
# ``program.*argument``, which takes seconds on a long line of repeated words.
_CURL_SENDS = re.compile(
    r"\s(?:-[a-zA-Z]*[FdTK]|--(?:data|form|upload-file|json|config|url-query)\b)"
    r"|\s(?:-[a-zA-Z]*X\s*|--request[\s=]+)(?!GET\b|HEAD\b)\w|[$`]"
)
_SENDS_WITH = [
    (re.compile(r"\bcurl\b"), _CURL_SENDS),
    (re.compile(r"\bwget\b"), re.compile(r"\s--(?:post|body|method|config)|[$`]")),
    (re.compile(r"\b(?:https?|xh)\s"), re.compile(r"\b(?:POST|PUT|PATCH|DELETE)\b")),
    (re.compile(r"\brsync\b"), re.compile(r"\w:|rsync://")),
    (re.compile(r"\burlopen\("), re.compile(r"data")),
]
_GIT = re.compile(r"\bgit\b")
_GIT_ASKS = re.compile(
    r"(?<!stash)\s(?:push|send-pack|send-email)\b"
    # Settings that make git run a command, or send elsewhere.
    r"|\balias\.|\bcredential\.|\bpager\.|\binclude(?:if)?\.|\bsequence\.editor|\bdiff\.external"
    r"|\bcore\.(?:hookspath|sshcommand|editor|pager|fsmonitor|askpass|gitproxy)"
    r"|\.(?:textconv|command|cmd|driver|process|clean|smudge|program|helper|(?:push)?insteadof)\b",
    re.IGNORECASE,
)
_GIT_FILES = re.compile(
    r"\.git/(?:hooks|config)\b|\.gitconfig\b"
    r"|\bGIT_(?:SSH|CONFIG|EDITOR|PAGER|EXTERNAL|ASKPASS|SEQUENCE|PROXY)\w*="
)

_SEND = re.compile(
    # Programs that talk to another computer.
    r"(?:^|[\s;|&(`/])(?:scp|sftp|ftp|lftp|ssh|nc|ncat|netcat|socat|telnet|rclone|gsutil|s3cmd"
    r"|sendmail|mailx|mutt|swaks|ngrok|cloudflared|croc|wormhole)\s+\S"
    r"|/dev/(?:tcp|udp)/|\bopenssl\s+s_client"
    r"|\baws\s+s3|\b(?:docker|podman|gem|helm)\s+push\b|\btwine\s+upload"
    r"|\b(?:npm|yarn|pnpm|cargo|poetry|uv|flit|hatch)\s+publish\b"
    r"|\bgh\s+(?:pr|issue|release|repo|gist|api|secret|variable|workflow|run|ssh-key)\b"
    r"(?!\s+(?:view|list|status|diff|checks|clone)\b)"
    # The same from a script.
    r"|\b(?:requests|httpx|session|client)\.(?:post|put|patch)\("
    r"|\bsmtplib\b|\bsocket\.(?:socket|create_connection)|\bparamiko\b"
    r"|\bmethod['\"]?\s*[:=]\s*['\"]?(?:POST|PUT|PATCH|DELETE)",
    re.MULTILINE,
)

_PEBBLE = re.compile(
    r"\b(?:PEBBLE|TURNSTONE)_[A-Z]|\b(?:pebble|turnstone)(?:-(?:admin|server|console)\b|\.db\b)"
    r"|(?:\.config|\.local/share|/etc|/var/lib|~)/\.?(?:pebble|turnstone)\b"
    r"|(?<![\w.])/data(?:/|\b)|/workspace/repos\b|/v1/api/"
    r"|\b(?:psql|pg_dump|pg_restore)\b|\bpostgres(?:ql)?(?:\+\w+)?://"
)
_PEBBLE_CODE = str(Path(pebble.__file__).resolve().parent)

#: Tools whose ``command`` is run by a shell.
_RUNS_COMMANDS = frozenset({"bash", "watch", "kb"})
#: What these write is not something they read or send.
_ONLY_PATH = frozenset({"write_file", "edit_file"})
#: What they open could carry something out in the address.
_OPENS = frozenset({"browser", "web_fetch"})
#: These send work out by themselves.
_ALWAYS = frozenset({"publish_work"})


#: Longer texts are not searched, they ask.
_MAX_CHARS = 10_000


def _follows(program: re.Pattern[str], what: re.Pattern[str], line: str) -> bool:
    first = program.search(line)
    return first is not None and what.search(line, first.end()) is not None


def _touches(text: str, *, command: bool) -> bool:
    if len(text) > _MAX_CHARS or _PEBBLE_CODE in text:
        return True
    text = text.replace("\\\n", " ")
    # A shell drops quotes and backslashes: g"i"t is git.
    return any(_found(t, command) for t in {text, re.sub(r"['\"\\]", "", text)})


def _found(text: str, command: bool) -> bool:
    if any(p.search(text) for p in (_KEYS, _PEBBLE, _GIT_FILES)):
        return True
    if any(_follows(_GIT, _GIT_ASKS, part) for part in re.split(r"[\n;|&]", text)):
        return True
    if not command:
        return False
    lines = text.split("\n")
    return bool(_SEND.search(text)) or any(
        _follows(program, what, line) for line in lines for program, what in _SENDS_WITH
    )


def _strings(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list | tuple):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def needs_person(item: dict[str, Any]) -> bool:
    """Whether this call is one of those a person always decides.

    Only asked in a chat on Auto.
    """
    name = item.get("func_name")
    if name in _ALWAYS:
        return True
    args = item.get("func_args")
    if name in _OPENS and isinstance(args, dict) and carries_data(str(args.get("url", ""))):
        return True
    # One of many addresses of one site, or found by agent_needs_person.
    if item.get("often") or item.get("carries_data"):
        return True
    if name in _ONLY_PATH and isinstance(args, dict):
        args = args.get("path")
    texts = _strings(args)
    if sum(map(len, texts)) > _MAX_CHARS:
        return True
    return any(_touches(s, command=name in _RUNS_COMMANDS) for s in texts)


def agent_needs_person(item: dict[str, Any]) -> bool:
    """The same for a call that a sub-agent otherwise makes without the gate.

    Searches and addresses are only checked for data.  The words for commands would
    stop ordinary research, such as a search for "session cookies".
    """
    if item.get("func_name") == "web_search":
        return search_carries_data(str(item.get("query", "")))
    if item.get("func_name") == "web_fetch":
        return bool(item.get("often")) or carries_data(str(item.get("url", "")))
    args = {k: v for k, v in item.items() if k not in ("header", "preview")}
    return needs_person({**item, "func_args": args})


# ---------------------------------------------------------------------------
# Scripts a command runs
# ---------------------------------------------------------------------------

_INTERPRETER = re.compile(
    r"(?:ba|z|da|k|fi)?sh|python[\d.]*|pypy[\d.]*|node|nodejs|deno|bun|ruby|perl|php|lua|Rscript"
    r"|osascript|pwsh|tsx|ts-node"
)
_SHELL = re.compile(r"(?:ba|z|da|k|fi)?sh")
_KEYWORDS = frozenset({"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "time"})
#: They run the command that follows, somewhere after their own options.
_WRAPPERS = frozenset(
    [
        "env",
        "nohup",
        "nice",
        "command",
        "exec",
        "builtin",
        "timeout",
        "gtimeout",
        "stdbuf",
        "xargs",
        "setsid",
        "sudo",
        "doas",
        "caffeinate",
        "uv",
        "poetry",
        "pipenv",
        "pdm",
        "parallel",
    ]
)
#: They fetch or build the text they run.
_UNSEEN = frozenset(
    ["eval", "alias", "npx", "uvx", "bunx", "pnpx", "pipx", "pushd", "popd", "trap"]
)
#: May stand before a script: they do not change files.
_QUIET = frozenset(
    [
        "cd",
        "echo",
        "printf",
        "export",
        "set",
        "unset",
        "mkdir",
        "ls",
        "pwd",
        "true",
        "test",
        "[",
        "chmod",
        "date",
        "cat",
        "head",
        "tail",
        "grep",
        "rg",
        "jq",
        "sort",
        "uniq",
        "wc",
        "sleep",
        "which",
        "for",
        "in",
        "done",
        "fi",
        "#",
    ]
)
_SYSTEM = ("/bin/", "/sbin/", "/usr/", "/opt/homebrew/", "/nix/store/")
_LOADS_CODE = re.compile(r"(?:PATH|LD_\w+|DYLD_\w+|BASH_ENV|ENV|NODE_OPTIONS|PYTHONSTARTUP)=")
_COMPUTED = re.compile(r"[$*?\[{]")


class _CannotTellError(Exception):
    """What runs cannot be seen from the command."""


class _Scripts:
    def __init__(self, cwd: str | None, limit: int) -> None:
        self.cwd = cwd
        self.left = limit
        self.found: dict[str, str] = {}
        self.changed = False  # something before may have written a file

    # -- files ---------------------------------------------------------------

    def _path(self, word: str) -> Path:
        path = Path(os.path.expanduser(word))
        if _COMPUTED.search(word) or (self.cwd is None and not path.is_absolute()):
            raise _CannotTellError
        return path if path.is_absolute() else Path(self.cwd or "/") / path

    def _show(self, path: Path) -> None:
        if self.changed:
            raise _CannotTellError
        text = _read(path, self.left)
        if text is None or _touches(str(path.resolve()), command=False):
            raise _CannotTellError
        if _touches(text, command=True):
            raise _CannotTellError
        self.left -= len(text)
        self.found[str(path)] = text
        self.changed = True  # a script may write the next one

    # -- commands ------------------------------------------------------------

    def scan(self, command: str) -> None:
        if "`" in command:
            raise _CannotTellError
        lexer = shlex.shlex(command.replace("\\\n", " "), posix=True, punctuation_chars=";|&()<>\n")
        lexer.whitespace, lexer.commenters, lexer.whitespace_split = " \t\r", "", True
        try:
            words = list(lexer)
        except ValueError as exc:
            raise _CannotTellError from exc
        part: list[str] = []
        first = True
        for word in [*words, ";"]:
            is_operator = bool(word) and not word.strip(";|&()<>\n")
            if not is_operator or (word.strip("<>&") == "" and word.strip("&")):
                part.append(word)
                continue
            if part:
                self._run(part, only_cd=first and word == "&&")
                first = False
            part = []

    def _run(self, words: list[str], *, only_cd: bool = False) -> None:
        for word in words:
            if _LOADS_CODE.match(word):
                raise _CannotTellError
            start, end = word.find("$("), word.rfind(")")
            if 0 <= start < end:  # inside quotes
                self.scan(word[start + 2 : end])
        while words and (words[0] in _KEYWORDS or re.match(r"\w+=", words[0])):
            words = words[1:]
        if not words:
            return
        name = words[0]
        if name == "cd":
            # Followed only when every later command runs there for sure.
            target = words[1] if only_cd and len(words) == 2 else ""
            self.cwd = str(self._path(target)) if target and target != "-" else None
            return
        base = name.rsplit("/", 1)[-1]
        wraps = base in _WRAPPERS or (base == "find" and {"-exec", "-execdir", "-ok"} & {*words})
        if wraps:
            for i in range(1, len(words)):
                self._command(words[i:], sure=False)
        else:
            self._command(words, sure=True)
        writes = any(">" in w and not w.strip("<>&") for w in words)
        if name not in _QUIET or writes:
            self.changed = True

    def _command(self, words: list[str], *, sure: bool) -> None:
        name, rest = words[0], words[1:]
        base = name.rsplit("/", 1)[-1]
        if base in _UNSEEN or (sure and _COMPUTED.search(name) and name not in ("[", "[[")):
            raise _CannotTellError
        if name == "source" or (sure and name == "."):
            if not rest:
                raise _CannotTellError
            self._show(self._path(rest[0]))
        elif _INTERPRETER.fullmatch(base):
            if "/" in name and not str(self._path(name).resolve()).startswith(_SYSTEM):
                raise _CannotTellError
            self._interpreter(base, rest)
        elif "/" in name:
            path = self._path(name)
            if not path.is_dir() and not str(path.resolve()).startswith(_SYSTEM):
                self._show(path)

    def _interpreter(self, name: str, args: list[str]) -> None:
        shell = bool(_SHELL.fullmatch(name))
        args = args[1:] if name in ("deno", "bun") and args[:1] == ["run"] else args
        i = 0
        while i < len(args):
            arg = args[i]
            following = args[i + 1] if i + 1 < len(args) else ""
            if shell and re.fullmatch(r"-[a-z]*c", arg):
                self.scan(following)
                return
            if not shell and arg in ("-c", "-e", "-E", "-p", "-pe", "-ne", "--eval", "--print"):
                return  # the code is in the command
            if arg == "-m" and name.startswith("py"):
                self._module(following)
                return
            if arg in ("--version", "-V", "--help"):
                return
            if arg.startswith(("-r", "--re", "--im", "--lo", "--rc", "--init")):
                raise _CannotTellError  # loads another file first
            if arg == "<<":
                return  # the code is in the command
            if arg == "-" or not arg.strip("<>&"):
                i += 1
            elif arg in ("-o", "+o", "-O", "-W", "-X"):
                i += 2
            elif arg.startswith("-"):
                i += 1
            else:
                self._show(self._path(arg))
                return
        raise _CannotTellError  # it reads the code from somewhere else

    def _module(self, name: str) -> None:
        if self.cwd is None:
            raise _CannotTellError
        base = Path(self.cwd, *name.split("."))
        for path in (base.with_name(base.name + ".py"), base / "__main__.py"):
            if path.exists():
                self._show(path)


def _read(path: Path, limit: int) -> str | None:
    """The whole text, or ``None`` when it is no text or too long."""
    try:
        if not path.is_file() or path.stat().st_size > limit:
            return None
        return path.read_text("utf-8")
    except (OSError, ValueError):
        return None


def files_it_runs(item: dict[str, Any], cwd: str | None, limit: int) -> dict[str, str] | None:
    """The scripts this call runs, by path, for the judge to read.

    ``None`` when that cannot be told, when one cannot be shown whole, or when
    one does what always asks a person.
    """
    command = item.get("command")
    if item.get("func_name") not in _RUNS_COMMANDS or not isinstance(command, str):
        return {}
    if _touches(command, command=True):
        return None
    scripts = _Scripts(cwd, limit)
    try:
        scripts.scan(command)
    except (_CannotTellError, OSError, RuntimeError, ValueError):
        return None
    if item["func_name"] != "bash" and scripts.found:
        return None  # it runs later or elsewhere; the file may be another by then
    return scripts.found


def still_the_same(files: dict[str, str]) -> bool:
    return all(_read(Path(path), len(text) * 4 + 4) == text for path, text in files.items())
