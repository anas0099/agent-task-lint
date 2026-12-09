"""The backend interface shared by the local and Docker verifiers."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from agent_task_lint.model import RunResult
from agent_task_lint.task import TaskContext

OUTPUT_TAIL_LINES = 40
DEFAULT_AGENT_TIMEOUT = 600.0
DEFAULT_VERIFIER_TIMEOUT = 300.0
HOOK_TIMEOUT = 300.0


@dataclass(frozen=True)
class Hooks:
    """Extra steps around the agent phase of one run, used by mutation testing.

    Each script is bash. It runs in the agent's working directory with
    ``ATL_MUTATION_DIR`` set to a scratch directory outside it (and ``ATL_PYTHON``
    to a Python interpreter, where the backend knows one). ``files`` are written
    into that directory before anything runs; after the run its contents are
    copied to the host directory ``collect``, if given.

    ``pre_agent`` runs before the oracle (or the null agent), ``post_agent`` after
    it and before the tests are copied in, ``post_tests`` after the tests, whatever
    their result. A failing ``pre_agent`` or ``post_agent`` turns the run into a
    setup error; ``post_tests`` failures are ignored.
    """

    files: Mapping[str, str] = field(default_factory=dict)
    pre_agent: str | None = None
    post_agent: str | None = None
    post_tests: str | None = None
    collect: Path | None = None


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
        self,
        ctx: TaskContext,
        *,
        oracle: bool,
        label: str,
        timeouts: PhaseTimeouts,
        hooks: Hooks | None = None,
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
