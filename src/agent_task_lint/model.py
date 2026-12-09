"""Core data types shared by rules, the engine, reporters and verification."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any


class Severity(str, Enum):
    """How serious a finding is. Ordered: info < warning < error."""

    INFO = "info"
    WARNING = "warning"
    ERROR = "error"

    @property
    def rank(self) -> int:
        return _RANKS[self]

    @classmethod
    def parse(cls, value: str) -> Severity:
        try:
            return cls(value.strip().lower())
        except ValueError:
            choices = ", ".join(s.value for s in cls)
            raise ValueError(f"unknown severity {value!r} (expected one of: {choices})") from None


_RANKS = {Severity.INFO: 1, Severity.WARNING: 2, Severity.ERROR: 3}


class Family(str, Enum):
    """Rule families. The hundreds digit of a rule id encodes the family."""

    STRUCTURE = "structure"
    LEAKAGE = "leakage"
    REWARD_HACKING = "reward-hacking"
    UNSTATED = "unstated-requirements"
    DOCKERFILE = "dockerfile"
    VERIFICATION = "verification"

    @property
    def label(self) -> str:
        return _FAMILY_TITLES[self]


_FAMILY_TITLES = {
    Family.STRUCTURE: "Structure",
    Family.LEAKAGE: "Leakage",
    Family.REWARD_HACKING: "Reward hacking",
    Family.UNSTATED: "Unstated requirements",
    Family.DOCKERFILE: "Dockerfile hygiene",
    Family.VERIFICATION: "Verification (runtime)",
}


@dataclass(frozen=True)
class RuleInfo:
    """Static description of a rule, used by the catalog, reporters and SARIF."""

    id: str
    name: str
    severity: Severity
    family: Family
    summary: str
    rationale: str
    hint: str
    runtime: bool = False


@dataclass(frozen=True)
class Hit:
    """A raw match produced by a rule check, before config and suppressions apply."""

    message: str
    path: Path | None = None
    line: int | None = None
    column: int | None = None
    hint: str | None = None


@dataclass(frozen=True)
class Finding:
    """A reported problem with its final severity and location."""

    rule_id: str
    severity: Severity
    message: str
    task: Path
    path: Path | None = None
    line: int | None = None
    column: int | None = None
    hint: str | None = None

    def sort_key(self) -> tuple[str, int, int, str, str]:
        return (
            str(self.path or self.task),
            self.line or 0,
            self.column or 0,
            self.rule_id,
            self.message,
        )


@dataclass(frozen=True)
class RunResult:
    """Outcome of one verification run (oracle or null agent) in a backend."""

    label: str
    agent: str
    passed: bool
    stage: str
    exit_code: int | None
    duration: float
    timed_out: bool = False
    output: str = ""
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "label": self.label,
            "agent": self.agent,
            "passed": self.passed,
            "stage": self.stage,
            "exit_code": self.exit_code,
            "duration_sec": round(self.duration, 3),
            "timed_out": self.timed_out,
            "error": self.error,
        }


@dataclass
class TaskResult:
    """All findings for one task package, plus verification runs if any."""

    root: Path
    task_id: str
    findings: list[Finding] = field(default_factory=list)
    runs: list[RunResult] | None = None
    notes: list[str] = field(default_factory=list)

    def count(self, severity: Severity) -> int:
        return sum(1 for f in self.findings if f.severity is severity)
