"""SARIF 2.1.0 output, suitable for GitHub code scanning (upload-sarif)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from agent_task_lint import __version__
from agent_task_lint.model import Finding, RuleInfo, Severity, TaskResult
from agent_task_lint.registry import all_rules
from agent_task_lint.report.paths import display_path

SARIF_SCHEMA = "https://json.schemastore.org/sarif-2.1.0.json"
SARIF_VERSION = "2.1.0"
INFORMATION_URI = "https://github.com/anas0099/agent-task-lint"
LEVELS = {Severity.ERROR: "error", Severity.WARNING: "warning", Severity.INFO: "note"}


def _pascal(name: str) -> str:
    return "".join(part.capitalize() for part in name.split("-"))


def rule_descriptor(info: RuleInfo) -> dict[str, Any]:
    return {
        "id": info.id,
        "name": _pascal(info.name),
        "shortDescription": {"text": info.summary},
        "fullDescription": {"text": info.rationale},
        "help": {
            "text": f"{info.rationale} Fix: {info.hint}",
            "markdown": f"{info.rationale}\n\n**Fix:** {info.hint}",
        },
        "helpUri": f"{INFORMATION_URI}#rule-catalog",
        "defaultConfiguration": {"level": LEVELS[info.severity]},
        "properties": {
            "tags": ["ai-evaluation", info.family.value],
            "problem.severity": "recommendation"
            if info.severity is Severity.INFO
            else info.severity.value,
        },
    }


def _artifact(finding: Finding, base: Path | None) -> tuple[str, int | None]:
    path = finding.path
    line = finding.line
    if path is None or path.is_dir():
        # Code scanning needs a file; point task-level findings at task.toml or the
        # instruction when one exists.
        for candidate in ("task.toml", "instruction.md"):
            if (finding.task / candidate).is_file():
                return display_path(finding.task / candidate, base), 1
        return display_path(path or finding.task, base), None
    return display_path(path, base), line


def _fingerprint(finding: Finding, uri: str) -> str:
    raw = f"{finding.rule_id}|{uri}|{finding.message}"
    return hashlib.sha256(raw.encode()).hexdigest()[:32]


def results_to_sarif(results: Sequence[TaskResult], base: Path | None = None) -> dict[str, Any]:
    rules = [r.info for r in all_rules()]
    index = {info.id: i for i, info in enumerate(rules)}
    sarif_results: list[dict[str, Any]] = []
    for result in results:
        for finding in result.findings:
            uri, line = _artifact(finding, base)
            region: dict[str, Any] = {"startLine": line or 1}
            if line and finding.column:
                region["startColumn"] = finding.column
            sarif_results.append(
                {
                    "ruleId": finding.rule_id,
                    "ruleIndex": index[finding.rule_id],
                    "level": LEVELS[finding.severity],
                    "message": {"text": finding.message},
                    "locations": [
                        {
                            "physicalLocation": {
                                "artifactLocation": {"uri": uri, "uriBaseId": "%SRCROOT%"},
                                "region": region,
                            }
                        }
                    ],
                    "partialFingerprints": {"atlFindingHash/v1": _fingerprint(finding, uri)},
                    "properties": {"task": result.task_id},
                }
            )
    return {
        "$schema": SARIF_SCHEMA,
        "version": SARIF_VERSION,
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "agent-task-lint",
                        "version": __version__,
                        "semanticVersion": __version__,
                        "informationUri": INFORMATION_URI,
                        "rules": [rule_descriptor(info) for info in rules],
                    }
                },
                "columnKind": "unicodeCodePoints",
                "results": sarif_results,
            }
        ],
    }


def render_sarif(results: Sequence[TaskResult], base: Path | None = None) -> str:
    return json.dumps(results_to_sarif(results, base), indent=2) + "\n"
