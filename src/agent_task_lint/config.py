"""Configuration: task layout, rule selection, severity overrides and rule options.

Configuration is read from ``atl.toml`` (or ``.atl.toml``) at the top level, or
from the ``[tool.atl]`` table of a ``pyproject.toml``. Keys may use dashes or
underscores. Discovery walks upward from the first checked path.
"""

from __future__ import annotations

import dataclasses
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from agent_task_lint.model import RuleInfo, Severity

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover - exercised on Python 3.10 only
    import tomli as tomllib

CONFIG_FILENAMES = ("atl.toml", ".atl.toml")

DEFAULT_REQUIRED_KEYS = ("id", "difficulty", "agent.timeout_sec", "verifier.timeout_sec")
# Harbor tasks name themselves in ``[task] name`` and carry no difficulty label.
HARBOR_REQUIRED_KEYS = ("task.name", "agent.timeout_sec", "verifier.timeout_sec")
DEFAULT_DIFFICULTIES = ("easy", "medium", "hard")
DEFAULT_MUTATION_LIMIT = 12
DEFAULT_WRITABLE = (
    "/app",
    "/workspace",
    "/tmp",
    "/var/tmp",
    "/home",
    "/root",
    "/srv",
    "/data",
    "/output",
    "/mnt",
)


class ConfigError(Exception):
    """Raised for unreadable or invalid configuration."""


@dataclass(frozen=True)
class Layout:
    """Where each part of a task package lives, relative to the task root."""

    instruction: str = "instruction.md"
    task_config: str = "task.toml"
    environment: str = "environment"
    dockerfile: str = "environment/Dockerfile"
    docker_context: str = "environment"
    tests: str = "tests"
    test_script: str = "tests/test.sh"
    solution: str = "solution"
    solve_script: str = "solution/solve.sh"


@dataclass(frozen=True)
class Settings:
    """Effective settings for a lint or verify run."""

    layout: Layout = field(default_factory=Layout)
    select: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()
    severity: Mapping[str, Severity] = field(default_factory=dict)
    fail_on: Severity | None = Severity.ERROR
    # None picks a default per task: HARBOR_REQUIRED_KEYS for Harbor-style task.toml
    # files, DEFAULT_REQUIRED_KEYS otherwise. An explicit list applies to every task.
    required_keys: tuple[str, ...] | None = None
    difficulties: tuple[str, ...] = DEFAULT_DIFFICULTIES
    timeout_min_sec: float = 10.0
    timeout_max_sec: float = 86400.0
    agent_workdir: str = "/app"
    agent_writable_paths: tuple[str, ...] = DEFAULT_WRITABLE
    similarity_threshold: float = 0.9
    min_instruction_words: int = 25
    search_environment: bool = True
    require_dockerfile: bool = True
    mutations: bool = False
    mutation_limit: int = DEFAULT_MUTATION_LIMIT
    source: Path | None = None

    def is_enabled(self, rule_id: str) -> bool:
        if self.select and not any(rule_id.startswith(code) for code in self.select):
            return False
        return not any(rule_id.startswith(code) for code in self.ignore)

    def severity_for(self, info: RuleInfo) -> Severity:
        best: tuple[int, Severity] | None = None
        for code, severity in self.severity.items():
            if info.id.startswith(code) and (best is None or len(code) > best[0]):
                best = (len(code), severity)
        return best[1] if best else info.severity

    def replace(self, **changes: Any) -> Settings:
        return dataclasses.replace(self, **changes)


_LAYOUT_KEYS = {f.name for f in dataclasses.fields(Layout)}
_SCALAR_KEYS = {
    "timeout_min_sec": float,
    "timeout_max_sec": float,
    "agent_workdir": str,
    "similarity_threshold": float,
    "min_instruction_words": int,
    "search_environment": bool,
    "require_dockerfile": bool,
    "mutations": bool,
    "mutation_limit": int,
}
_LIST_KEYS = {"select", "ignore", "required_keys", "difficulties", "agent_writable_paths"}
_TOP_KEYS = {"layout", "severity", "fail_on", *_SCALAR_KEYS, *_LIST_KEYS}


def _norm(key: str) -> str:
    return key.replace("-", "_")


def find_config(start: Path) -> Path | None:
    """Return the nearest config file at or above ``start``, if any."""
    current = start.resolve()
    if current.is_file():
        current = current.parent
    for directory in (current, *current.parents):
        for name in CONFIG_FILENAMES:
            candidate = directory / name
            if candidate.is_file():
                return candidate
        pyproject = directory / "pyproject.toml"
        if pyproject.is_file() and _pyproject_section(pyproject) is not None:
            return pyproject
    return None


def _read_toml(path: Path) -> dict[str, Any]:
    try:
        with path.open("rb") as handle:
            return tomllib.load(handle)
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{path}: {exc}") from exc


def _pyproject_section(path: Path) -> dict[str, Any] | None:
    try:
        data = _read_toml(path)
    except ConfigError:
        return None
    tool = data.get("tool")
    if isinstance(tool, dict) and isinstance(tool.get("atl"), dict):
        return tool["atl"]
    return None


def load_config(path: Path) -> Settings:
    """Load settings from an ``atl.toml`` or a ``pyproject.toml`` with ``[tool.atl]``."""
    if path.name == "pyproject.toml":
        data = _pyproject_section(path)
        if data is None:
            raise ConfigError(f"{path}: no [tool.atl] table")
    else:
        data = _read_toml(path)
    return settings_from_mapping(data, source=path)


def _codes(value: Any, key: str, known: set[str]) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(f"'{key}' must be a list of rule codes")
    codes = tuple(v.strip().upper() for v in value)
    for code in codes:
        if not any(rule_id.startswith(code) for rule_id in known):
            raise ConfigError(f"'{key}': {code!r} does not match any rule")
    return codes


def parse_rule_codes(value: str) -> tuple[str, ...]:
    """Parse a comma separated CLI list such as ``ATL3,ATL501``."""
    from agent_task_lint.registry import known_ids

    codes = [part for part in (p.strip() for p in value.split(",")) if part]
    return _codes(codes, "rule list", known_ids())


def settings_from_mapping(data: Mapping[str, Any], source: Path | None = None) -> Settings:
    """Validate a raw mapping and build :class:`Settings` from it."""
    from agent_task_lint.registry import known_ids

    known = known_ids()
    values: dict[str, Any] = {}
    for raw_key, value in data.items():
        key = _norm(raw_key)
        if key not in _TOP_KEYS:
            raise ConfigError(f"unknown config key {raw_key!r}")
        if key == "layout":
            if not isinstance(value, dict):
                raise ConfigError("'layout' must be a table")
            layout: dict[str, str] = {}
            for layout_key, layout_value in value.items():
                norm_key = _norm(layout_key)
                if norm_key not in _LAYOUT_KEYS:
                    raise ConfigError(f"unknown layout key {layout_key!r}")
                if not isinstance(layout_value, str) or not layout_value:
                    raise ConfigError(f"layout.{layout_key} must be a non-empty string")
                layout[norm_key] = layout_value
            values["layout"] = Layout(**layout)
        elif key == "severity":
            if not isinstance(value, dict):
                raise ConfigError("'severity' must be a table of RULE = 'level'")
            severities: dict[str, Severity] = {}
            for code, level in value.items():
                _codes([code], "severity", known)
                try:
                    severities[code.upper()] = Severity.parse(str(level))
                except ValueError as exc:
                    raise ConfigError(f"severity.{code}: {exc}") from None
            values["severity"] = severities
        elif key == "fail_on":
            values["fail_on"] = parse_fail_on(str(value))
        elif key in ("select", "ignore"):
            values[key] = _codes(value, raw_key, known)
        elif key in _LIST_KEYS:
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise ConfigError(f"'{raw_key}' must be a list of strings")
            values[key] = tuple(value)
        else:
            expected = _SCALAR_KEYS[key]
            if expected is float and isinstance(value, int) and not isinstance(value, bool):
                value = float(value)
            if not isinstance(value, expected) or (
                expected is not bool and isinstance(value, bool)
            ):
                raise ConfigError(f"'{raw_key}' must be of type {expected.__name__}")
            if key == "mutation_limit" and value < 1:
                raise ConfigError(f"'{raw_key}' must be at least 1")
            values[key] = value
    return Settings(source=source, **values)


def parse_fail_on(value: str) -> Severity | None:
    if value.strip().lower() == "never":
        return None
    try:
        return Severity.parse(value)
    except ValueError as exc:
        raise ConfigError(f"fail-on: {exc}; or 'never'") from None


def resolve_settings(
    paths: Sequence[Path], config: Path | None = None, isolated: bool = False
) -> Settings:
    """Find and load settings for a run, honoring ``--config`` and ``--isolated``."""
    if config is not None:
        return load_config(config)
    if isolated or not paths:
        return Settings()
    found = find_config(paths[0])
    return load_config(found) if found else Settings()
