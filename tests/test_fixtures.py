"""Each bundled fixture plants a known set of problems; the clean one plants none."""

from __future__ import annotations

import pytest

from agent_task_lint.config import Settings
from agent_task_lint.engine import discover_tasks, lint_paths

from helpers import FIXTURES, ids, lint

EXPECTED = {
    "clean-task": set(),
    "constant-command": set(),
    "flaky-tests": set(),
    "null-agent-passes": set(),
    "broken-structure": {"ATL101", "ATL103", "ATL105", "ATL106", "ATL107", "ATL108"},
    "leaky-dockerfile": {"ATL201", "ATL202", "ATL203", "ATL204", "ATL206"},
    "trivial-tests": {"ATL301", "ATL302", "ATL304", "ATL305", "ATL311", "ATL312"},
    "unpinned-image": {"ATL501", "ATL502", "ATL503", "ATL504", "ATL505", "ATL506"},
    "unstated-literal": {"ATL308", "ATL401", "ATL402", "ATL403", "ATL404", "ATL405"},
}


def test_every_fixture_is_listed() -> None:
    on_disk = {p.name for p in FIXTURES.iterdir() if p.is_dir()}
    assert on_disk == set(EXPECTED)


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_fixture_findings(name: str) -> None:
    assert ids(lint(FIXTURES / name)) == EXPECTED[name]


def test_clean_fixture_has_no_findings_at_any_severity() -> None:
    assert lint(FIXTURES / "clean-task") == []


def test_folder_discovery_finds_all_fixtures() -> None:
    tasks = discover_tasks([FIXTURES], Settings().layout)
    assert sorted(t.name for t in tasks) == sorted(EXPECTED)
    results = lint_paths([FIXTURES], Settings())
    assert {r.task_id for r in results} == set(EXPECTED)
