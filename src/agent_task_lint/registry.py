"""Rule registry. Rules register themselves with the :func:`rule` decorator."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from agent_task_lint.model import Family, Hit, RuleInfo, Severity

if TYPE_CHECKING:
    from agent_task_lint.task import TaskContext

CheckFn = Callable[["TaskContext"], Iterable[Hit]]


@dataclass(frozen=True)
class Rule:
    info: RuleInfo
    check: CheckFn | None

    @property
    def id(self) -> str:
        return self.info.id


_RULES: dict[str, Rule] = {}


def _add(info: RuleInfo, check: CheckFn | None) -> None:
    if info.id in _RULES:
        raise ValueError(f"duplicate rule id {info.id}")
    _RULES[info.id] = Rule(info=info, check=check)


def rule(
    rule_id: str,
    name: str,
    severity: Severity,
    family: Family,
    *,
    summary: str,
    rationale: str,
    hint: str,
) -> Callable[[CheckFn], CheckFn]:
    """Register a static rule implemented by the decorated check function."""

    def decorator(func: CheckFn) -> CheckFn:
        info = RuleInfo(rule_id, name, severity, family, summary, rationale, hint)
        _add(info, func)
        return func

    return decorator


def runtime_rule(
    rule_id: str,
    name: str,
    severity: Severity,
    *,
    summary: str,
    rationale: str,
    hint: str,
) -> RuleInfo:
    """Register a rule whose findings come from ``atl verify`` instead of a static check."""
    info = RuleInfo(
        rule_id, name, severity, Family.VERIFICATION, summary, rationale, hint, runtime=True
    )
    _add(info, None)
    return info


def _load() -> None:
    # Importing the package registers every rule module as a side effect.
    import agent_task_lint.rules
    import agent_task_lint.verify.runner  # noqa: F401


def all_rules() -> list[Rule]:
    _load()
    return [_RULES[key] for key in sorted(_RULES)]


def get_rule(rule_id: str) -> Rule:
    _load()
    return _RULES[rule_id]


def known_ids() -> set[str]:
    _load()
    return set(_RULES)
