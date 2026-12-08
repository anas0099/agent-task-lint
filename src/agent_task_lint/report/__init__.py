"""Output formats: human text, JSON and SARIF 2.1.0."""

from agent_task_lint.report.json_report import render_json
from agent_task_lint.report.paths import display_path
from agent_task_lint.report.sarif import render_sarif
from agent_task_lint.report.text import render_text

__all__ = ["FORMATS", "display_path", "render_json", "render_sarif", "render_text"]

FORMATS = ("text", "json", "sarif")
