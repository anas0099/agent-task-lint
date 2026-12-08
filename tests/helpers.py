"""Shared helpers for the test suite."""

from __future__ import annotations

import shutil
import textwrap
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from agent_task_lint.config import Settings
from agent_task_lint.engine import lint_task
from agent_task_lint.model import Finding

FIXTURES = Path(__file__).parent / "fixtures"

Files = Mapping[str, "str | None"]
MakeTask = Callable[..., Path]


@dataclass(frozen=True)
class RuleCase:
    """A positive and a negative example for one rule.

    ``positive`` files are written over a copy of ``base``; the rule must fire.
    ``negative`` files are written over a fresh copy; the rule must stay quiet.
    A value of None deletes the file or directory.
    """

    rule_id: str
    positive: Files
    negative: Files = field(default_factory=dict)
    base: str = "clean-task"
    note: str = ""
    settings: Mapping[str, object] = field(default_factory=dict)

    @property
    def id(self) -> str:
        return f"{self.rule_id}-{self.note}" if self.note else self.rule_id


def write_files(root: Path, files: Files) -> None:
    for rel, content in files.items():
        path = root / rel
        if content is None:
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(textwrap.dedent(content).lstrip("\n"), encoding="utf-8")


def case_settings(case: RuleCase) -> Settings:
    return Settings().replace(**case.settings) if case.settings else Settings()


def copy_fixture(dest_parent: Path, base: str, files: Files | None = None) -> Path:
    root = dest_parent / base
    shutil.copytree(FIXTURES / base, root)
    write_files(root, files or {})
    return root


def read_fixture(rel: str) -> str:
    return (FIXTURES / rel).read_text(encoding="utf-8")


def lint(root: Path, settings: Settings | None = None) -> list[Finding]:
    return lint_task(root, settings or Settings()).findings


def ids(findings: list[Finding]) -> set[str]:
    return {f.rule_id for f in findings}


def of_rule(findings: list[Finding], rule_id: str) -> list[Finding]:
    return [f for f in findings if f.rule_id == rule_id]


def assert_fires(case: RuleCase, make_task: MakeTask) -> list[Finding]:
    root = make_task(case.positive, base=case.base)
    findings = lint(root, case_settings(case))
    assert case.rule_id in ids(findings), (
        f"{case.id}: expected {case.rule_id}, got {sorted(ids(findings))}"
    )
    return findings


def assert_quiet(case: RuleCase, make_task: MakeTask) -> None:
    root = make_task(case.negative, base=case.base)
    findings = of_rule(lint(root, case_settings(case)), case.rule_id)
    assert not findings, f"{case.id}: unexpected {[f.message for f in findings]}"
