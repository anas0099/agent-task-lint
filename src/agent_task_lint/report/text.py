"""Human-readable output, ruff/flake8 style: ``path:line:col: severity RULE message``."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from agent_task_lint.model import Finding, Severity, TaskResult
from agent_task_lint.report.paths import display_path

_RESET = "\033[0m"
_COLORS = {
    Severity.ERROR: "\033[31m",
    Severity.WARNING: "\033[33m",
    Severity.INFO: "\033[36m",
}
_BOLD = "\033[1m"
_DIM = "\033[2m"
_GREEN = "\033[32m"


class _Style:
    def __init__(self, color: bool) -> None:
        self.color = color

    def __call__(self, text: str, code: str) -> str:
        return f"{code}{text}{_RESET}" if self.color else text


def _location(finding: Finding, base: Path | None) -> str:
    target = finding.path or finding.task
    text = display_path(target, base)
    if finding.line:
        text += f":{finding.line}"
        if finding.column:
            text += f":{finding.column}"
    return text


def _plural(count: int, word: str) -> str:
    return f"{count} {word}{'' if count == 1 else 's'}"


def render_text(
    results: Sequence[TaskResult],
    *,
    color: bool = False,
    show_hints: bool = True,
    base: Path | None = None,
    verbose: bool = False,
) -> str:
    style = _Style(color)
    lines: list[str] = []
    for result in results:
        if result.runs is not None:
            lines.extend(_render_runs(result, style, verbose))
        for finding in result.findings:
            severity = style(f"{finding.severity.value:<7}", _COLORS[finding.severity])
            rule_id = style(finding.rule_id, _BOLD)
            lines.append(f"{_location(finding, base)}: {severity} {rule_id} {finding.message}")
            if show_hints and finding.hint:
                lines.append(style(f"    hint: {finding.hint}", _DIM))
    lines.append(_summary(results, style))
    return "\n".join(lines) + "\n"


def _render_runs(result: TaskResult, style: _Style, verbose: bool) -> list[str]:
    lines = [f"{display_path(result.root)} ({result.task_id})"]
    for run in result.runs or []:
        expected = run.agent in ("oracle", "recorder")
        ok = run.passed == expected and not run.error
        if run.error:
            verdict = style("ERROR", _COLORS[Severity.ERROR])
        else:
            word = "pass" if run.passed else "fail"
            verdict = style(word, _GREEN if ok else _COLORS[Severity.ERROR])
        want = "expect pass" if expected else "expect fail"
        lines.append(f"  {run.label:<14} {verdict:<4}  ({want}, {run.duration:.2f}s)")
        if (verbose or not ok) and run.output:
            for text in run.output.splitlines()[-15:]:
                lines.append(style(f"    | {text}", _DIM))
    lines.extend(style(f"  note: {note}", _DIM) for note in result.notes)
    return lines


def _summary(results: Sequence[TaskResult], style: _Style) -> str:
    errors = sum(r.count(Severity.ERROR) for r in results)
    warnings = sum(r.count(Severity.WARNING) for r in results)
    infos = sum(r.count(Severity.INFO) for r in results)
    total = errors + warnings + infos
    tasks = len(results)
    if total == 0:
        return style(f"All checks passed ({_plural(tasks, 'task')}).", _GREEN)
    affected = sum(1 for r in results if r.findings)
    counts = ", ".join(
        part
        for part in (
            _plural(errors, "error") if errors else "",
            _plural(warnings, "warning") if warnings else "",
            f"{infos} info" if infos else "",
        )
        if part
    )
    return (
        f"Found {_plural(total, 'problem')} ({counts}) in {affected} of {_plural(tasks, 'task')}."
    )
