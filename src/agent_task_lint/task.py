"""A loaded task package with lazily computed, cached views for the rules."""

from __future__ import annotations

import ast
import posixpath
import re
import sys
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path
from typing import Any

from agent_task_lint.analysis.corpus import Corpus
from agent_task_lint.analysis.deps import verifier_dependency_names
from agent_task_lint.analysis.dockerfile import Instruction, parse_dockerfile
from agent_task_lint.analysis.files import TextFile, read_sqlite_schema, read_text, walk_files
from agent_task_lint.analysis.literals import LiteralReport, extract
from agent_task_lint.analysis.pyast import PyModule
from agent_task_lint.analysis.shell import join_continuations, program_name, split_commands
from agent_task_lint.config import DEFAULT_REQUIRED_KEYS, HARBOR_REQUIRED_KEYS, Settings

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

# Mounts the agent never sees; files there are put in place for grading.
HIDDEN_MOUNTS = ("/tests", "/solution", "/oracle")
_SHUTIL_COPIES = {"shutil.copy", "shutil.copyfile", "shutil.copy2"}

_TOML_LINE = re.compile(r"line (\d+), column (\d+)")
_HEREDOC_MARK = re.compile(r"<<-?\s*([\"']?)([A-Za-z_][A-Za-z0-9_]*)\1")
_REDIRECT = re.compile(r"(?<![<\d&])>{1,2}\s*([^\s<>|;&]+)")
_TEE = re.compile(r"\btee\s+(?:-a\s+)?([^\s<>|;&-][^\s<>|;&]*)")
_VAR_PREFIX = re.compile(r"^(\$\{[^}]*\}|\$[A-Za-z_][A-Za-z0-9_]*)/")


@dataclass(frozen=True)
class Artifact:
    """A file the oracle ships or writes: a file in solution/ or a heredoc in solve.sh."""

    source: Path
    line: int
    target: str
    text: str


def is_test_filename(name: str) -> bool:
    return name.endswith(".py") and (name.startswith("test_") or name.endswith("_test.py"))


class TaskContext:
    """Everything the rules need to know about one task package."""

    def __init__(self, root: Path, settings: Settings) -> None:
        self.root = root
        self.settings = settings
        self.layout = settings.layout

    # Paths -------------------------------------------------------------------

    def path(self, rel: str) -> Path:
        return self.root / rel

    @property
    def instruction_path(self) -> Path:
        return self.path(self.layout.instruction)

    @property
    def config_path(self) -> Path:
        return self.path(self.layout.task_config)

    @property
    def environment_dir(self) -> Path:
        return self.path(self.layout.environment)

    @property
    def tests_dir(self) -> Path:
        return self.path(self.layout.tests)

    @property
    def solution_dir(self) -> Path:
        return self.path(self.layout.solution)

    @property
    def dockerfile_path(self) -> Path:
        return self.path(self.layout.dockerfile)

    @property
    def solve_script(self) -> Path:
        return self.path(self.layout.solve_script)

    @property
    def test_script(self) -> Path:
        return self.path(self.layout.test_script)

    # Instruction and config --------------------------------------------------

    @cached_property
    def instruction_text(self) -> str:
        return read_text(self.instruction_path) or ""

    @cached_property
    def _config(self) -> tuple[dict[str, Any] | None, str | None, int | None]:
        path = self.config_path
        if not path.is_file():
            return None, None, None
        try:
            return tomllib.loads(path.read_text(encoding="utf-8")), None, None
        except (OSError, UnicodeDecodeError) as exc:
            return None, str(exc), None
        except tomllib.TOMLDecodeError as exc:
            match = _TOML_LINE.search(str(exc))
            return None, str(exc), int(match.group(1)) if match else None

    @property
    def config(self) -> dict[str, Any] | None:
        return self._config[0]

    @property
    def config_error(self) -> tuple[str, int | None] | None:
        _, error, line = self._config
        return (error, line) if error else None

    @cached_property
    def config_text(self) -> str:
        return read_text(self.config_path) or ""

    def config_value(self, dotted: str) -> Any:
        current: Any = self.config
        for part in dotted.split("."):
            if not isinstance(current, dict) or part not in current:
                return None
            current = current[part]
        return current

    def config_key_line(self, dotted: str) -> int | None:
        """Best-effort line number of a dotted key in task.toml."""
        *tables, key = dotted.split(".")
        wanted = ".".join(tables)
        current = ""
        pattern = re.compile(rf"^\s*{re.escape(key)}\s*=")
        for number, line in enumerate(self.config_text.splitlines(), start=1):
            header = re.match(r"^\s*\[+\s*([^\]]+?)\s*\]+", line)
            if header:
                current = header.group(1).strip()
                continue
            if current == wanted and pattern.match(line):
                return number
        return None

    @cached_property
    def task_id(self) -> str:
        value = self.config_value("id") or self.config_value("metadata.id")
        return str(value) if value else self.root.name

    # Harbor task.toml semantics ------------------------------------------------

    @cached_property
    def is_harbor(self) -> bool:
        """True when task.toml looks like a Harbor task (``[task] name`` plus an
        ``[agent]`` or ``[verifier]`` table) rather than a flat ``id = ...`` file."""
        config = self.config
        if not config or "id" in config:
            return False
        return self.config_value("task.name") is not None and (
            isinstance(config.get("agent"), dict) or isinstance(config.get("verifier"), dict)
        )

    @cached_property
    def required_keys(self) -> tuple[str, ...]:
        """Configured required keys, or the Harbor defaults for Harbor tasks."""
        if self.settings.required_keys is not None:
            return self.settings.required_keys
        return HARBOR_REQUIRED_KEYS if self.is_harbor else DEFAULT_REQUIRED_KEYS

    @cached_property
    def verifier_separate(self) -> bool:
        """``[verifier] environment_mode = "separate"``: the grader runs in its own
        container and only the declared ``artifacts`` reach it from the agent."""
        return self.config_value("verifier.environment_mode") == "separate"

    @cached_property
    def artifact_paths(self) -> tuple[str, ...]:
        """In-container paths listed in ``artifacts`` (top level or under ``[verifier]``).

        Entries may be strings or tables with a ``source`` key (Harbor's
        multi-service form); both are returned as normalized absolute paths.
        """
        found: list[str] = []
        for source in self._raw_artifacts:
            if source.startswith("/"):
                normalized = posixpath.normpath(source)
                if normalized not in found:
                    found.append(normalized)
        return tuple(found)

    @property
    def artifacts_scope_writes(self) -> bool:
        """Whether agent-controlled paths are exactly the declared artifacts."""
        return self.verifier_separate and bool(self.artifact_paths)

    def is_artifact(self, value: str) -> bool:
        """Is ``value`` one of the declared artifacts (an agent deliverable)?

        Absolute paths must match an artifact exactly; relative paths match on
        the basename of a file-like artifact.
        """
        if not self.artifact_paths:
            return False
        if value.startswith("/"):
            return posixpath.normpath(value) in self.artifact_paths
        base = posixpath.basename(value.rstrip("/"))
        return any(posixpath.basename(a) == base for a in self.artifact_paths)

    @cached_property
    def verifier_dependencies(self) -> frozenset[str]:
        """Normalized names of packages the grader itself installs.

        Read from the verifier side of the task: dependency manifests and lock
        files in tests/ and install commands in tests/Dockerfile and tests/*.sh.
        A test that imports one of these is using a grader library, not calling
        the agent's code.
        """
        return verifier_dependency_names(self.test_files)

    # Environment ---------------------------------------------------------------

    @cached_property
    def environment_files(self) -> list[Path]:
        return list(walk_files(self.environment_dir))

    def environment_rel(self, path: Path) -> str:
        return path.relative_to(self.environment_dir).as_posix()

    @cached_property
    def environment_text_files(self) -> list[TextFile]:
        files: list[TextFile] = []
        for path in self.environment_files:
            text = read_text(path)
            if text is not None:
                files.append(TextFile(path, self.environment_rel(path), text))
        return files

    @cached_property
    def environment_rel_paths(self) -> set[str]:
        return {self.environment_rel(p) for p in self.environment_files}

    @cached_property
    def environment_basenames(self) -> set[str]:
        return {p.name for p in self.environment_files}

    @cached_property
    def environment_module_names(self) -> set[str]:
        names: set[str] = set()
        for path in self.environment_files:
            if path.suffix == ".py" and path.stem != "__init__":
                names.add(path.stem)
            if path.name == "__init__.py":
                names.add(path.parent.name)
        return names

    @cached_property
    def dockerfile(self) -> list[Instruction] | None:
        text = read_text(self.dockerfile_path)
        return parse_dockerfile(text) if text is not None else None

    @cached_property
    def corpus(self) -> Corpus:
        environment: list[str] = []
        if self.settings.search_environment:
            environment = [f.text for f in self.environment_text_files]
            environment += [s for s in map(read_sqlite_schema, self.environment_files) if s]
        return Corpus(self.instruction_text, environment)

    @cached_property
    def instruction_corpus(self) -> Corpus:
        return Corpus(self.instruction_text)

    # Tests -------------------------------------------------------------------

    @cached_property
    def test_files(self) -> list[Path]:
        return list(walk_files(self.tests_dir))

    @cached_property
    def test_basenames(self) -> set[str]:
        return {p.name for p in self.test_files}

    @cached_property
    def python_modules(self) -> list[PyModule]:
        modules: list[PyModule] = []
        for path in self.test_files:
            if path.suffix != ".py":
                continue
            source = read_text(path) or ""
            modules.append(PyModule.parse(path, source, is_test_filename(path.name)))
        return modules

    @cached_property
    def test_modules(self) -> list[PyModule]:
        """Test-named modules that pytest collects.

        When the test scripts only hand pytest explicit files
        (``pytest /tests/test_scoring.py``), any other test_*.py file is a helper
        those files import (``from test_trace_runner import run_traces``), not a
        test module. Otherwise every test-named module counts.
        """
        modules = [m for m in self.python_modules if m.is_test_file]
        targets = self.pytest_file_targets
        if targets is None:
            return modules
        collected = [m for m in modules if m.path.name in targets]
        return collected or modules

    @cached_property
    def pytest_file_targets(self) -> frozenset[str] | None:
        """Basenames of the .py files the test scripts pass to pytest, or None when
        some pytest call collects a directory, gets no paths, or none is found."""
        targets: set[str] = set()
        found = False
        for script in self.shell_scripts:
            for _, line in join_continuations(script.text):
                for tokens in split_commands(line):
                    args = _pytest_args(tokens)
                    if args is None:
                        continue
                    found = True
                    files = _pytest_paths(args)
                    if files is None:
                        return None
                    targets.update(files)
        return frozenset(targets) if found else None

    @cached_property
    def tests_module_names(self) -> set[str]:
        names = {m.path.stem for m in self.python_modules}
        names |= {p.parent.name for p in self.test_files if p.name == "__init__.py"}
        return names

    @cached_property
    def restored_paths(self) -> set[str]:
        """Absolute paths the grader overwrites with a copy from a hidden mount, such
        as ``install /tests/oracle.hpp /app/oracle.hpp`` in test.sh or
        ``shutil.copyfile("/tests/oracle.hpp", "/app/oracle.hpp")``. Whatever the
        agent left at such a path is replaced before grading."""

        def hidden(path: str) -> bool:
            return any(path == m or path.startswith(m + "/") for m in HIDDEN_MOUNTS)

        restored: set[str] = set()

        def add(sources: list[str], dest: str) -> None:
            if not dest.startswith("/") or not any(hidden(s) for s in sources):
                return
            dest = posixpath.normpath(dest)
            restored.add(dest)
            # `cp /tests/x /app/` and `shutil.copy(src, "/app")` copy into a directory.
            restored.update(posixpath.join(dest, posixpath.basename(s)) for s in sources)

        for script in self.shell_scripts:
            for _, line in join_continuations(script.text):
                for tokens in split_commands(line):
                    if program_name(tokens[0]) not in ("cp", "install"):
                        continue
                    operands = [t for t in tokens[1:] if not t.startswith("-")]
                    if len(operands) >= 2:
                        add(operands[:-1], operands[-1])

        for module in self.python_modules:
            for func, stmt in module.scopes():
                env = module.env_for(func)
                for node in ast.walk(stmt):
                    if not (
                        isinstance(node, ast.Call)
                        and len(node.args) >= 2
                        and module.call_name(node) in _SHUTIL_COPIES
                    ):
                        continue
                    source = module.resolve(node.args[0], env)
                    dest = module.resolve(node.args[1], env)
                    if isinstance(source, str) and isinstance(dest, str):
                        add([source], dest)
        return restored

    @cached_property
    def shell_scripts(self) -> list[TextFile]:
        scripts: list[TextFile] = []
        for path in self.test_files:
            if path.suffix == ".sh":
                text = read_text(path)
                if text is not None:
                    scripts.append(TextFile(path, path.relative_to(self.root).as_posix(), text))
        return scripts

    @cached_property
    def test_text_files(self) -> list[TextFile]:
        files: list[TextFile] = []
        for path in self.test_files:
            text = read_text(path)
            if text is not None:
                files.append(TextFile(path, path.relative_to(self.tests_dir).as_posix(), text))
        return files

    @cached_property
    def agent_module_names(self) -> set[str]:
        """Modules that belong to the agent: those in environment/ plus the path
        components of declared artifacts (``/app/vllm/vllm/reasoning`` -> vllm)."""
        names = set(self.environment_module_names)
        for artifact in self.artifact_paths:
            parts = [p for p in artifact.split("/") if p][1:]
            names.update(posixpath.splitext(part)[0] for part in parts)
        return names

    @cached_property
    def literals(self) -> LiteralReport:
        return extract(
            self.python_modules,
            self.agent_module_names,
            self.tests_module_names,
            self.verifier_dependencies,
            frozenset(self.test_basenames),
        )

    # Solution ------------------------------------------------------------------

    @cached_property
    def solution_files(self) -> list[Path]:
        return list(walk_files(self.solution_dir))

    @cached_property
    def solution_artifacts(self) -> list[Artifact]:
        artifacts: list[Artifact] = []
        for path in self.solution_files:
            text = read_text(path)
            if text is None:
                continue
            rel = path.relative_to(self.solution_dir).as_posix()
            artifacts.append(Artifact(path, 1, rel, text))
            if path.suffix == ".sh":
                artifacts.extend(heredoc_writes(path, text))
        return artifacts

    # Helpers -------------------------------------------------------------------

    def rel(self, path: Path) -> str:
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return str(path)

    def workspace_rel(self, value: str) -> str | None:
        """Map an absolute in-container path to a path relative to the agent workdir."""
        workdir = self.settings.agent_workdir.rstrip("/") + "/"
        if value.startswith(workdir):
            return value[len(workdir) :]
        if value.startswith("./"):
            return value[2:]
        if not value.startswith("/") and not value.startswith("~"):
            return value
        return None

    def is_agent_writable(self, value: str) -> bool:
        """Can the agent control the file the grader sees at ``value``?

        With a separate verifier and declared artifacts, only the artifacts reach
        the grader, and only those collected from the agent's own service count:
        an absolute path counts when it is such an artifact or lies under one, and a
        relative path counts when it names a file artifact or when an artifact is an
        explicit directory (``"/app/"``), since the grader's working directory may
        then hold agent files. Otherwise every path under the agent workdir or a
        configured writable root counts.
        """
        if self.artifacts_scope_writes:
            agent_paths = [
                posixpath.normpath(raw) for raw in self._agent_artifacts if raw.startswith("/")
            ]
            if not value.startswith("/"):
                base = posixpath.basename(value.rstrip("/"))
                return any(posixpath.basename(a) == base for a in agent_paths) or any(
                    raw.endswith("/") for raw in self._agent_artifacts
                )
            normalized = posixpath.normpath(value)
            return any(
                normalized == a or normalized.startswith(a.rstrip("/") + "/") for a in agent_paths
            )
        if not value.startswith("/"):
            return True
        normalized = posixpath.normpath(value)
        for prefix in (self.settings.agent_workdir, *self.settings.agent_writable_paths):
            prefix = prefix.rstrip("/")
            if normalized == prefix or normalized.startswith(prefix + "/"):
                return True
        return False

    @cached_property
    def _raw_artifacts(self) -> tuple[str, ...]:
        return tuple(source for source, _ in self._artifact_entries)

    @cached_property
    def _artifact_entries(self) -> tuple[tuple[str, str | None], ...]:
        """(source, service) for every declared artifact; service is None when unset."""
        entries: list[tuple[str, str | None]] = []
        for key in ("artifacts", "verifier.artifacts"):
            value = self.config_value(key)
            if isinstance(value, list):
                for entry in value:
                    source = entry.get("source") if isinstance(entry, dict) else entry
                    service = entry.get("service") if isinstance(entry, dict) else None
                    if isinstance(source, str):
                        entries.append((source, service if isinstance(service, str) else None))
        return tuple(entries)

    @cached_property
    def _agent_artifacts(self) -> tuple[str, ...]:
        """Raw sources of the artifacts collected from the agent's own container.

        Harbor runs the agent in the ``main`` service. An artifact collected from
        another service (``{ source = "/tmp/results.json", service = "customer" }``)
        is written by that service, not by the agent.
        """
        return tuple(
            source for source, service in self._artifact_entries if service in (None, "main")
        )


def heredoc_writes(path: Path, text: str) -> list[Artifact]:
    """Files written by ``cat > FILE <<EOF`` or ``tee FILE <<EOF`` heredocs in a script."""
    artifacts: list[Artifact] = []
    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        mark = _HEREDOC_MARK.search(line)
        if not mark or not re.search(r"\b(cat|tee)\b", line):
            continue
        rest = line[: mark.start()] + " " + line[mark.end() :]
        found = _TEE.search(rest) or _REDIRECT.search(rest)
        if not found:
            continue
        tag = mark.group(2)
        body: list[str] = []
        for candidate in lines[number:]:
            if candidate.strip() == tag:
                break
            body.append(candidate)
        target = _VAR_PREFIX.sub("", found.group(1).strip("'\""))
        artifacts.append(Artifact(path, number, target, "\n".join(body) + ("\n" if body else "")))
    return artifacts


# pytest options whose value is the next token (`--ctrf out.json`, `-p no:cacheprovider`).
_PYTEST_VALUE_OPTIONS = frozenset(
    {
        "-p",
        "-k",
        "-m",
        "-c",
        "-o",
        "-W",
        "-n",
        "-r",
        "--ctrf",
        "--junitxml",
        "--junit-xml",
        "--rootdir",
        "--confcutdir",
        "--basetemp",
        "--log-file",
        "--json-report-file",
        "--html",
        "--deselect",
        "--ignore",
        "--ignore-glob",
        "--tb",
        "--maxfail",
        "--timeout",
        "--durations",
        "--cov",
        "--cov-report",
        "--import-mode",
        "--capture",
        "--override-ini",
        "--pyargs",
        "--log-level",
        "--report-log",
        "--dist",
    }
)


def _pytest_args(tokens: list[str]) -> list[str] | None:
    """The arguments after ``pytest`` / ``python -m pytest`` in a simple command."""
    for index, token in enumerate(tokens):
        if program_name(token) in ("pytest", "py.test"):
            return tokens[index + 1 :]
        if token == "-m" and index + 1 < len(tokens) and tokens[index + 1] == "pytest":
            return tokens[index + 2 :]
    return None


def _pytest_paths(args: list[str]) -> set[str] | None:
    """Basenames of the file targets, or None if pytest would collect a directory."""
    files: set[str] = set()
    skip = False
    for arg in args:
        if skip:
            skip = False
            continue
        if arg.startswith("-"):
            skip = arg in _PYTEST_VALUE_OPTIONS
            continue
        if arg in (">", ">>", "2>", "2>&1") or arg.startswith((">", "2>")):
            break
        path = arg.split("::", 1)[0]
        if not path.endswith(".py"):
            return None
        files.add(posixpath.basename(path))
    return files or None
