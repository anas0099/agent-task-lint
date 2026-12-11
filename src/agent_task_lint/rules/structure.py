"""ATL1xx: the task package is complete and its metadata is well formed."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

from agent_task_lint.model import Family, Hit, Severity
from agent_task_lint.registry import rule
from agent_task_lint.task import TaskContext, is_test_filename

_PLACEHOLDER = re.compile(r"\b(TODO|TBD|FIXME)\b|lorem ipsum|<insert[^>]*>|\[insert[^\]]*\]", re.I)
_UPPER_ONLY = re.compile(r"\b(TODO|TBD|FIXME)\b")


@rule(
    "ATL101",
    "missing-required-file",
    Severity.ERROR,
    Family.STRUCTURE,
    summary="A required part of the package is missing: instruction, task.toml, "
    "environment, Dockerfile, tests or the oracle solution.",
    rationale="A harness cannot build, run or grade an incomplete task, and a task without "
    "an oracle cannot be shown to be solvable.",
    hint="Add the missing file, or point the layout at it in atl.toml.",
)
def missing_required_file(ctx: TaskContext) -> Iterator[Hit]:
    layout = ctx.layout
    required: list[tuple[str, bool, str]] = [
        (layout.instruction, True, "the task instruction"),
        (layout.task_config, True, "the task metadata"),
        (layout.environment, False, "the agent environment"),
        (layout.tests, False, "the hidden grader tests"),
        (layout.solve_script, True, "the oracle solution"),
    ]
    if ctx.settings.require_dockerfile:
        required.insert(3, (layout.dockerfile, True, "the environment image definition"))
    for rel, is_file, what in required:
        path = ctx.path(rel)
        present = path.is_file() if is_file else path.is_dir()
        if not present:
            kind = "file" if is_file else "directory"
            yield Hit(f"Missing {kind} {rel} ({what})")
    if ctx.tests_dir.is_dir() and not any(
        is_test_filename(p.name) or p.suffix == ".sh" for p in ctx.test_files
    ):
        yield Hit(f"{layout.tests}/ has no test files (test_*.py, *_test.py or a .sh entry point)")


@rule(
    "ATL102",
    "invalid-task-config",
    Severity.ERROR,
    Family.STRUCTURE,
    summary="task.toml is not valid TOML.",
    rationale="Harnesses read timeouts and metadata from task.toml; a parse error usually "
    "means the task is skipped or run with defaults nobody chose.",
    hint="Fix the TOML syntax at the reported line.",
)
def invalid_task_config(ctx: TaskContext) -> Iterator[Hit]:
    error = ctx.config_error
    if error:
        message, line = error
        yield Hit(f"{ctx.layout.task_config} does not parse: {message}", ctx.config_path, line)


@rule(
    "ATL103",
    "missing-config-key",
    Severity.ERROR,
    Family.STRUCTURE,
    summary="task.toml lacks a required key (by default id, difficulty and the agent and "
    "verifier timeouts; for Harbor tasks task.name and the two timeouts).",
    rationale="Missing timeouts fall back to harness defaults, which silently changes how "
    "hard the task is; missing ids break result tracking.",
    hint="Add the key, or change `required-keys` in atl.toml to match your harness.",
)
def missing_config_key(ctx: TaskContext) -> Iterator[Hit]:
    if ctx.config is None:
        return
    for dotted in ctx.required_keys:
        if ctx.config_value(dotted) is None:
            yield Hit(
                f"{ctx.layout.task_config} is missing required key `{dotted}`", ctx.config_path, 1
            )


def _difficulty(ctx: TaskContext) -> tuple[Any, str]:
    for key in ("difficulty", "metadata.difficulty"):
        value = ctx.config_value(key)
        if value is not None:
            return value, key
    return None, "difficulty"


@rule(
    "ATL104",
    "invalid-difficulty",
    Severity.WARNING,
    Family.STRUCTURE,
    summary="The difficulty label is not one of the allowed values.",
    rationale="Free-form difficulty labels make per-difficulty reporting meaningless.",
    hint="Use one of the configured `difficulties` (default: easy, medium, hard).",
)
def invalid_difficulty(ctx: TaskContext) -> Iterator[Hit]:
    value, key = _difficulty(ctx)
    allowed = ctx.settings.difficulties
    if value is not None and str(value).lower() not in allowed:
        yield Hit(
            f"difficulty {value!r} is not one of: {', '.join(allowed)}",
            ctx.config_path,
            ctx.config_key_line(key),
        )


def _timeouts(data: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        dotted = f"{prefix}{key}"
        if isinstance(value, dict):
            yield from _timeouts(value, f"{dotted}.")
        elif key == "timeout_sec" or key.endswith("_timeout_sec") or key == "timeout":
            yield dotted, value


@rule(
    "ATL105",
    "bad-timeout",
    Severity.WARNING,
    Family.STRUCTURE,
    summary="A timeout is not a positive number or falls outside the configured bounds.",
    rationale="Zero, negative or absurd timeouts either fail every run or let a hung agent "
    "burn hours of compute.",
    hint="Use a number of seconds within `timeout-min-sec`..`timeout-max-sec`.",
)
def bad_timeout(ctx: TaskContext) -> Iterator[Hit]:
    low, high = ctx.settings.timeout_min_sec, ctx.settings.timeout_max_sec
    for dotted, value in _timeouts(ctx.config):
        line = ctx.config_key_line(dotted)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            yield Hit(
                f"`{dotted}` must be a number of seconds, got {value!r}", ctx.config_path, line
            )
        elif value <= 0:
            yield Hit(f"`{dotted}` must be positive, got {value}", ctx.config_path, line)
        elif not low <= value <= high:
            yield Hit(
                f"`{dotted}` = {value:g}s is outside the expected range {low:g}..{high:g}s",
                ctx.config_path,
                line,
            )


@rule(
    "ATL106",
    "thin-instruction",
    Severity.WARNING,
    Family.STRUCTURE,
    summary="instruction.md is empty or shorter than the configured minimum word count.",
    rationale="A one-line prompt almost always leaves out paths, formats and edge cases "
    "the grader checks.",
    hint="Describe inputs, outputs, file paths, formats and constraints explicitly.",
)
def thin_instruction(ctx: TaskContext) -> Iterator[Hit]:
    if not ctx.instruction_path.is_file():
        return
    words = len(re.findall(r"[A-Za-z0-9_]+", ctx.instruction_text))
    minimum = ctx.settings.min_instruction_words
    if words < minimum:
        yield Hit(
            f"{ctx.layout.instruction} has {words} words (minimum {minimum})",
            ctx.instruction_path,
            1,
        )


@rule(
    "ATL107",
    "placeholder-text",
    Severity.WARNING,
    Family.STRUCTURE,
    summary="Placeholder text such as TODO, TBD, FIXME or lorem ipsum in the instruction "
    "or task.toml.",
    rationale="Placeholders are a sign the task was published before it was finished.",
    hint="Replace the placeholder with the real content.",
)
def placeholder_text(ctx: TaskContext) -> Iterator[Hit]:
    for path, text in (
        (ctx.instruction_path, ctx.instruction_text),
        (ctx.config_path, ctx.config_text),
    ):
        for number, line in enumerate(text.splitlines(), start=1):
            match = _PLACEHOLDER.search(line)
            if not match:
                continue
            if match.group(1) and not _UPPER_ONLY.search(line):
                continue  # "todo" in prose (a todo app) is not a placeholder
            yield Hit(f"placeholder text {match.group(0)!r}", path, number, match.start() + 1)


@rule(
    "ATL108",
    "tests-not-collectable",
    Severity.ERROR,
    Family.STRUCTURE,
    summary="A grader test file has a syntax error or defines no test functions.",
    rationale="pytest reports zero collected tests as a failure in some harnesses and as a "
    "pass in others; either way the task is not being graded. Inherited test methods count, "
    "and a test_*.py file that another grader file imports, or that the test script does not "
    "hand to pytest, is a helper module.",
    hint="Fix the syntax error or add test_* functions.",
)
def tests_not_collectable(ctx: TaskContext) -> Iterator[Hit]:
    for module in ctx.python_modules:
        if module.syntax_error is not None:
            error = module.syntax_error
            yield Hit(
                f"syntax error: {error.msg}",
                module.path,
                error.lineno,
                error.offset,
            )
        elif (
            module.is_test_file
            and module in ctx.test_modules  # pytest is pointed at it
            and not module.collects_tests()
            # A test_*.py file another grader module imports is a helper
            # (`import test_scoring as domain`), not a pytest file.
            and not any(
                module.path.stem in other.imported_modules
                for other in ctx.python_modules
                if other is not module
            )
        ):
            yield Hit(f"{module.path.name} defines no test functions", module.path, 1)
