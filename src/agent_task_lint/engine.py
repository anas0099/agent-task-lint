"""Discover task packages, run the enabled rules and apply config and suppressions."""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Sequence
from pathlib import Path

from agent_task_lint.config import Layout, Settings
from agent_task_lint.model import Finding, Hit, RuleInfo, Severity, TaskResult
from agent_task_lint.registry import all_rules
from agent_task_lint.suppress import SuppressionIndex
from agent_task_lint.task import TaskContext

_SKIP_DIRS = frozenset({"node_modules", "__pycache__", "venv", "site-packages"})


class DiscoveryError(Exception):
    """Raised when a path holds no task packages."""


class RuleCrash(Exception):
    """Raised when a rule fails unexpectedly, with enough context to report it."""


def is_task_dir(path: Path, layout: Layout) -> bool:
    return (path / layout.task_config).is_file() or (path / layout.instruction).is_file()


def _walk(path: Path, layout: Layout) -> Iterator[Path]:
    if is_task_dir(path, layout):
        yield path
        return
    try:
        children = sorted(p for p in path.iterdir() if p.is_dir())
    except OSError:
        return
    for child in children:
        if child.name.startswith(".") or child.name in _SKIP_DIRS:
            continue
        yield from _walk(child, layout)


def discover_tasks(paths: Sequence[Path], layout: Layout) -> list[Path]:
    """Expand each path into task directories (a task itself, or a folder of tasks)."""
    tasks: list[Path] = []
    for path in paths:
        if not path.exists():
            raise DiscoveryError(f"{path}: no such file or directory")
        if not path.is_dir():
            raise DiscoveryError(f"{path}: not a directory (pass a task folder)")
        found = list(_walk(path, layout))
        if not found:
            raise DiscoveryError(
                f"{path}: no task found (looked for {layout.task_config} or {layout.instruction})"
            )
        tasks.extend(t for t in found if t not in tasks)
    return tasks


def make_finding(
    info: RuleInfo,
    hit: Hit,
    task: Path,
    settings: Settings,
    suppressions: SuppressionIndex,
) -> Finding | None:
    """Turn a raw hit into a finding, or None if it is suppressed inline."""
    if suppressions.suppressed(info.id, hit.path, hit.line):
        return None
    return Finding(
        rule_id=info.id,
        severity=settings.severity_for(info),
        message=hit.message,
        task=task,
        path=hit.path,
        line=hit.line,
        column=hit.column,
        hint=hit.hint or info.hint,
    )


def lint_task(root: Path, settings: Settings) -> TaskResult:
    ctx = TaskContext(root, settings)
    suppressions = SuppressionIndex()
    findings: list[Finding] = []
    for registered in all_rules():
        if registered.check is None or not settings.is_enabled(registered.id):
            continue
        try:
            hits = list(registered.check(ctx))
        except Exception as exc:  # a crashing rule must not look like a clean task
            raise RuleCrash(
                f"rule {registered.id} failed on {root}: {type(exc).__name__}: {exc}"
            ) from exc
        for hit in hits:
            finding = make_finding(registered.info, hit, root, settings, suppressions)
            if finding is not None:
                findings.append(finding)
    findings.sort(key=Finding.sort_key)
    return TaskResult(root=root, task_id=ctx.task_id, findings=findings)


def lint_paths(paths: Sequence[Path], settings: Settings) -> list[TaskResult]:
    return [lint_task(task, settings) for task in discover_tasks(paths, settings.layout)]


def should_fail(results: Iterable[TaskResult], fail_on: Severity | None) -> bool:
    if fail_on is None:
        return False
    return any(f.severity.rank >= fail_on.rank for r in results for f in r.findings)
