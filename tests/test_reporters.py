"""Text, JSON and SARIF output."""

from __future__ import annotations

import json
import re

from agent_task_lint import __version__
from agent_task_lint.config import Settings
from agent_task_lint.engine import lint_paths
from agent_task_lint.registry import all_rules
from agent_task_lint.report import render_json, render_sarif, render_text

from helpers import FIXTURES

LINE = re.compile(r"^(?P<path>[^:\s]+)(:\d+(:\d+)?)?: (error|warning|info)\s+ATL\d{3} .+$")


def results(*names: str):
    return lint_paths([FIXTURES / name for name in names], Settings())


def test_text_output_lines_and_summary() -> None:
    text = render_text(results("leaky-dockerfile", "clean-task"), base=FIXTURES.parent.parent)
    lines = text.strip().splitlines()
    findings = [line for line in lines if not line.startswith("    ")]
    assert all(LINE.match(line) for line in findings[:-1]), findings
    assert findings[-1].startswith("Found 7 problems (4 errors, 3 warnings) in 1 of 2 tasks")
    assert any(line.startswith("    hint: ") for line in lines)
    assert "\033[" not in text


def test_text_output_color_and_hints_toggle() -> None:
    text = render_text(results("trivial-tests"), color=True, show_hints=False)
    assert "\033[31m" in text
    assert "hint:" not in text


def test_text_output_clean() -> None:
    assert render_text(results("clean-task")).strip() == "All checks passed (1 task)."


def test_json_output_shape() -> None:
    data = json.loads(render_json(results("broken-structure", "clean-task")))
    assert data["tool"] == "agent-task-lint"
    assert data["version"] == __version__
    assert data["summary"]["tasks"] == 2
    assert data["summary"]["errors"] == 3
    broken = next(task for task in data["tasks"] if task["id"] == "broken-structure")
    rules = {finding["rule"] for finding in broken["findings"]}
    assert {"ATL101", "ATL108"} <= rules
    for finding in broken["findings"]:
        assert set(finding) == {"rule", "severity", "message", "path", "line", "column", "hint"}
    assert "runs" not in broken


def test_sarif_matches_the_2_1_0_shape() -> None:
    sarif = json.loads(render_sarif(results("leaky-dockerfile", "trivial-tests", "clean-task")))
    assert sarif["version"] == "2.1.0"
    assert sarif["$schema"].endswith("sarif-2.1.0.json")
    (run,) = sarif["runs"]
    driver = run["tool"]["driver"]
    assert driver["name"] == "agent-task-lint"
    assert driver["version"] == __version__
    rule_ids = [rule["id"] for rule in driver["rules"]]
    assert rule_ids == [r.id for r in all_rules()]
    for rule in driver["rules"]:
        assert rule["shortDescription"]["text"]
        assert rule["fullDescription"]["text"]
        assert rule["help"]["text"]
        assert rule["defaultConfiguration"]["level"] in {"error", "warning", "note"}
    assert run["results"], "expected results for the broken fixtures"
    for result in run["results"]:
        assert result["level"] in {"error", "warning", "note"}
        assert rule_ids[result["ruleIndex"]] == result["ruleId"]
        assert result["message"]["text"]
        (location,) = result["locations"]
        physical = location["physicalLocation"]
        uri = physical["artifactLocation"]["uri"]
        assert not uri.startswith("/") and "\\" not in uri
        assert physical["artifactLocation"]["uriBaseId"] == "%SRCROOT%"
        assert physical["region"]["startLine"] >= 1
        assert len(result["partialFingerprints"]["atlFindingHash/v1"]) == 32


def test_sarif_task_level_findings_point_at_a_file() -> None:
    sarif = json.loads(render_sarif(results("broken-structure")))
    missing = [r for r in sarif["runs"][0]["results"] if r["ruleId"] == "ATL101"]
    uri = missing[0]["locations"][0]["physicalLocation"]["artifactLocation"]["uri"]
    assert uri.endswith("broken-structure/task.toml")


def test_sarif_with_no_findings_is_valid() -> None:
    sarif = json.loads(render_sarif(results("clean-task")))
    assert sarif["runs"][0]["results"] == []
