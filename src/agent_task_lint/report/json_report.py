"""Machine-readable JSON output."""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_task_lint import __version__
from agent_task_lint.model import Finding, Severity, TaskResult
from agent_task_lint.report.paths import display_path


def finding_to_dict(finding: Finding, base: Path | None = None) -> dict[str, Any]:
    return {
        "rule": finding.rule_id,
        "severity": finding.severity.value,
        "message": finding.message,
        "path": display_path(finding.path, base) if finding.path else None,
        "line": finding.line,
        "column": finding.column,
        "hint": finding.hint,
    }


def results_to_dict(results: Sequence[TaskResult], base: Path | None = None) -> dict[str, Any]:
    tasks = []
    for result in results:
        entry: dict[str, Any] = {
            "path": display_path(result.root, base),
            "id": result.task_id,
            "findings": [finding_to_dict(f, base) for f in result.findings],
        }
        if result.runs is not None:
            entry["runs"] = [run.to_dict() for run in result.runs]
        if result.notes:
            entry["notes"] = list(result.notes)
        tasks.append(entry)
    return {
        "tool": "agent-task-lint",
        "version": __version__,
        "summary": {
            "tasks": len(results),
            "errors": sum(r.count(Severity.ERROR) for r in results),
            "warnings": sum(r.count(Severity.WARNING) for r in results),
            "info": sum(r.count(Severity.INFO) for r in results),
        },
        "tasks": tasks,
    }


def render_json(results: Sequence[TaskResult], base: Path | None = None) -> str:
    return json.dumps(results_to_dict(results, base), indent=2) + "\n"
