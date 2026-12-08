"""The backend interface shared by the local and Docker verifiers."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from agent_task_lint.model import RunResult
from agent_task_lint.task import TaskContext

OUTPUT_TAIL_LINES = 40
DEFAULT_AGENT_TIMEOUT = 600.0
DEFAULT_VERIFIER_TIMEOUT = 300.0


@dataclass(frozen=True)
class PhaseTimeouts:
    agent: float = DEFAULT_AGENT_TIMEOUT
    verifier: float = DEFAULT_VERIFIER_TIMEOUT

    @classmethod
    def for_task(cls, ctx: TaskContext, override: float | None = None) -> PhaseTimeouts:
        if override is not None:
            return cls(override, override)

        def pick(key: str, default: float) -> float:
            value = ctx.config_value(key)
            if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                return float(value)
            return default

        return cls(
            pick("agent.timeout_sec", DEFAULT_AGENT_TIMEOUT),
            pick("verifier.timeout_sec", DEFAULT_VERIFIER_TIMEOUT),
        )


class Backend(Protocol):
    """Runs one attempt: build a fresh environment, optionally apply the oracle, run tests."""

    name: str

    def unavailable_reason(self) -> str | None:
        """None when the backend can run, else a human-readable reason."""

    def run(
        self, ctx: TaskContext, *, oracle: bool, label: str, timeouts: PhaseTimeouts
    ) -> RunResult:
        """Run one attempt and report whether the tests passed."""

    def close(self, ctx: TaskContext) -> None:
        """Release anything built for ``ctx`` (images, temp dirs)."""


def tail(text: str, lines: int = OUTPUT_TAIL_LINES) -> str:
    parts = text.strip().splitlines()
    return "\n".join(parts[-lines:])


def relative_to(path: Path, base: Path) -> str | None:
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return None
