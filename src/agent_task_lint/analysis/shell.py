"""Light shell analysis: split command lines and find package installs and test runs.

This is deliberately approximate. It tokenizes with :mod:`shlex`, splits on
control operators and looks at each simple command. That is enough to spot
``pip install requests`` or ``pytest || true`` without a full shell grammar.
"""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass, field

_OPERATORS = frozenset({"&&", "||", ";", "|", "&", "(", ")", ";;", "|&"})
_PREFIX_WORDS = frozenset({"sudo", "env", "exec", "time", "nohup", "command", "builtin"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")

PIP_OPTIONS_WITH_VALUE = frozenset(
    {
        "-r",
        "--requirement",
        "-c",
        "--constraint",
        "-e",
        "--editable",
        "-i",
        "--index-url",
        "--extra-index-url",
        "-f",
        "--find-links",
        "-t",
        "--target",
        "--prefix",
        "--root",
        "--platform",
        "--python-version",
        "--implementation",
        "--abi",
        "--only-binary",
        "--no-binary",
        "--progress-bar",
        "--src",
        "--log",
        "--cache-dir",
        "--trusted-host",
        "--python",
        "--upgrade-strategy",
        "--report",
        "-C",
        "--config-settings",
    }
)
APT_OPTIONS_WITH_VALUE = frozenset({"-o", "-t", "--target-release", "-c", "--config-file"})


def join_continuations(text: str) -> list[tuple[int, str]]:
    """Fold backslash-continued lines. Returns (first line number, logical line)."""
    result: list[tuple[int, str]] = []
    buffer: list[str] = []
    start = 0
    for number, line in enumerate(text.splitlines(), start=1):
        if not buffer:
            start = number
        if line.rstrip().endswith("\\"):
            buffer.append(line.rstrip()[:-1])
            continue
        buffer.append(line)
        result.append((start, " ".join(part.strip() for part in buffer)))
        buffer = []
    if buffer:
        result.append((start, " ".join(part.strip() for part in buffer)))
    return result


def tokenize(command: str) -> list[str]:
    lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()")
    lexer.whitespace_split = True
    try:
        return list(lexer)
    except ValueError:
        return command.split()


def split_commands(command: str) -> list[list[str]]:
    """Split a command line into simple commands, dropping control operators."""
    commands: list[list[str]] = []
    current: list[str] = []
    for token in tokenize(command):
        if token in _OPERATORS:
            if current:
                commands.append(current)
            current = []
        else:
            current.append(token)
    if current:
        commands.append(current)
    stripped = [strip_prefix(cmd) for cmd in commands]
    return [cmd for cmd in stripped if cmd]


def strip_prefix(tokens: list[str]) -> list[str]:
    """Drop leading ``VAR=value`` assignments and wrappers such as ``sudo``."""
    index = 0
    while index < len(tokens) and (
        _ASSIGNMENT.match(tokens[index]) or tokens[index] in _PREFIX_WORDS
    ):
        index += 1
    return tokens[index:]


def program_name(token: str) -> str:
    return token.rsplit("/", 1)[-1]


@dataclass
class Install:
    """A package install found in a command."""

    manager: str
    packages: list[str] = field(default_factory=list)
    requirement_files: list[str] = field(default_factory=list)


def _is_python(name: str) -> bool:
    return re.fullmatch(r"python(\d+(\.\d+)?)?", name) is not None


def _pip_args(tokens: list[str]) -> list[str] | None:
    if not tokens:
        return None
    name = program_name(tokens[0])
    if re.fullmatch(r"pip(\d+(\.\d+)?)?", name) and len(tokens) > 1 and tokens[1] == "install":
        return tokens[2:]
    if _is_python(name) and tokens[1:4] == ["-m", "pip", "install"]:
        return tokens[4:]
    if name == "uv" and tokens[1:3] == ["pip", "install"]:
        return tokens[3:]
    return None


def find_pip_install(tokens: list[str]) -> Install | None:
    args = _pip_args(tokens)
    if args is None:
        return None
    install = Install(manager="pip")
    upgrade = any(arg in ("-U", "--upgrade") for arg in args)
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in PIP_OPTIONS_WITH_VALUE:
            if arg in ("-r", "--requirement") and index + 1 < len(args):
                install.requirement_files.append(args[index + 1])
            index += 2
            continue
        if arg.startswith("--requirement="):
            install.requirement_files.append(arg.split("=", 1)[1])
        elif not arg.startswith("-") and not (upgrade and arg in ("pip", "setuptools", "wheel")):
            install.packages.append(arg)
        index += 1
    return install


def find_apt_install(tokens: list[str]) -> Install | None:
    if not tokens or program_name(tokens[0]) not in ("apt-get", "apt", "aptitude"):
        return None
    if "install" not in tokens:
        return None
    install = Install(manager="apt")
    args = tokens[tokens.index("install") + 1 :]
    index = 0
    while index < len(args):
        arg = args[index]
        if arg in APT_OPTIONS_WITH_VALUE:
            index += 2
            continue
        if not arg.startswith("-"):
            install.packages.append(arg)
        index += 1
    return install


def pip_spec_is_pinned(spec: str) -> bool:
    """True when a pip requirement names an exact version or a fixed artifact."""
    spec = spec.strip().strip("'\"")
    if not spec or "$" in spec:
        return True
    if "==" in spec or " @ " in spec or "@" in spec.split(";")[0]:
        return True
    if spec.startswith((".", "/", "git+", "http://", "https://", "file:")):
        return True
    return spec.endswith((".whl", ".tar.gz", ".zip", ".tgz"))


def apt_spec_is_pinned(spec: str) -> bool:
    return "=" in spec or "$" in spec or spec.endswith(".deb")


def requirement_lines(text: str) -> list[tuple[int, str]]:
    """Requirement specifiers in a requirements file, with their line numbers."""
    result: list[tuple[int, str]] = []
    for number, raw in enumerate(text.splitlines(), start=1):
        line = raw.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        result.append((number, line))
    return result


def runs_test_suite(tokens: list[str]) -> str | None:
    """Describe what is run if the command invokes a grader test suite or the oracle."""
    if not tokens:
        return None
    name = program_name(tokens[0])
    if name in ("pytest", "py.test"):
        return "pytest"
    if _is_python(name) and len(tokens) >= 3 and tokens[1] == "-m" and tokens[2] == "pytest":
        return "pytest"
    candidates = tokens[1:2] if name in ("bash", "sh", "zsh", "source", ".") else tokens[:1]
    for token in candidates:
        base = program_name(token)
        if base in ("test.sh", "run-tests.sh", "run_tests.sh"):
            return base
        if base == "solve.sh":
            return "solve.sh"
    return None
