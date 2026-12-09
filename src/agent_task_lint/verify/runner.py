"""Orchestrate verification runs and turn their outcomes into ATL6xx findings.

The three questions every task must answer at runtime:

1. Does the oracle pass?           (ATL601 if it never does)
2. Does doing nothing fail?        (ATL602 if a null agent passes)
3. Is the verdict stable?          (ATL603 if repeated oracle runs disagree)

With ``mutations=True`` it also asks whether the grader notices when the oracle's
work is broken (ATL605, ATL606); see :mod:`agent_task_lint.verify.mutation`.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from agent_task_lint.config import Settings
from agent_task_lint.engine import make_finding
from agent_task_lint.model import Finding, Hit, RuleInfo, RunResult, Severity, TaskResult
from agent_task_lint.registry import runtime_rule
from agent_task_lint.suppress import SuppressionIndex
from agent_task_lint.task import TaskContext
from agent_task_lint.verify.base import Backend, PhaseTimeouts
from agent_task_lint.verify.mutation import MUTATION_RULES, run_mutations

ORACLE_FAILS = runtime_rule(
    "ATL601",
    "oracle-fails",
    Severity.ERROR,
    summary="The oracle solution does not pass the tests (or solve.sh itself fails or times out).",
    rationale="If the reference solution fails, the task is broken or impossible, and every "
    "model score on it is noise.",
    hint="Run the oracle by hand, read the test output below, and fix the oracle or the tests.",
)
NULL_AGENT_PASSES = runtime_rule(
    "ATL602",
    "null-agent-passes",
    Severity.ERROR,
    summary="The tests pass on the untouched environment, before any agent action.",
    rationale="A task that is already solved measures nothing. Typical causes: the bug was "
    "never planted, a stale output file ships in the image, or the tests check too little.",
    hint="Make sure the environment holds the unsolved state and the tests detect it.",
)
FLAKY = runtime_rule(
    "ATL603",
    "flaky-tests",
    Severity.ERROR,
    summary="Repeated oracle runs disagree: some pass, some fail.",
    rationale="Flaky graders make pass rates depend on luck, timing or leftover state rather "
    "than on the agent.",
    hint="Remove timing, ordering, randomness and shared-state dependencies from the tests.",
)
CANNOT_VERIFY = runtime_rule(
    "ATL604",
    "verification-error",
    Severity.ERROR,
    summary="Verification could not run: backend unavailable, image build failure, or "
    "missing oracle or tests.",
    rationale="An unverifiable task should be treated as unverified, not as passing.",
    hint="Fix the reported setup problem, or try the other backend.",
)


def _hit_location(ctx: TaskContext, stage: str) -> Path | None:
    if stage == "solve" and ctx.solve_script.is_file():
        return ctx.solve_script
    if ctx.test_script.is_file():
        return ctx.test_script
    if ctx.test_modules:
        return ctx.test_modules[0].path
    return None


def _describe_failure(run: RunResult) -> str:
    if run.timed_out:
        return f"{'solve.sh' if run.stage == 'solve' else 'the tests'} timed out"
    if run.stage == "solve":
        return f"solve.sh exited with code {run.exit_code}"
    return f"the tests exited with code {run.exit_code}"


def verify_task(
    root: Path,
    settings: Settings,
    backend: Backend,
    *,
    repeat: int = 3,
    null_agent: bool = True,
    timeout: float | None = None,
    mutations: bool | None = None,
    mutation_limit: int | None = None,
) -> TaskResult:
    """Run the oracle ``repeat`` times and a null agent once, and report problems.

    ``mutations`` and ``mutation_limit`` default to the ``mutations`` and
    ``mutation-limit`` config keys.
    """
    ctx = TaskContext(root, settings)
    suppressions = SuppressionIndex()
    findings: list[Finding] = []
    runs: list[RunResult] = []
    notes: list[str] = []
    if mutations is None:
        mutations = settings.mutations
    if mutation_limit is None:
        mutation_limit = settings.mutation_limit

    def report(info: RuleInfo, hit: Hit) -> None:
        if not settings.is_enabled(info.id):
            return
        finding = make_finding(info, hit, root, settings, suppressions)
        if finding is not None:
            findings.append(finding)

    missing = [
        ctx.rel(path)
        for path in (ctx.solve_script, ctx.tests_dir)
        if not (path.is_file() if path == ctx.solve_script else path.is_dir())
    ]
    reason = backend.unavailable_reason()
    if reason or missing:
        why = reason or f"missing {', '.join(missing)}"
        report(CANNOT_VERIFY, Hit(f"cannot verify with the {backend.name} backend: {why}"))
        return TaskResult(root=root, task_id=ctx.task_id, findings=findings, runs=runs)

    timeouts = PhaseTimeouts.for_task(ctx, timeout)
    try:
        for index in range(max(1, repeat)):
            label = f"oracle {index + 1}/{max(1, repeat)}"
            runs.append(backend.run(ctx, oracle=True, label=label, timeouts=timeouts))
        if null_agent:
            runs.append(backend.run(ctx, oracle=False, label="null agent", timeouts=timeouts))
        if mutations:
            _mutate(ctx, backend, timeouts, mutation_limit, runs, notes, report)
    finally:
        backend.close(ctx)

    broken = [run for run in runs if run.error]
    if broken:
        first = broken[0]
        report(CANNOT_VERIFY, Hit(f"{first.label}: {first.error}"))

    oracle_runs = [run for run in runs if run.agent == "oracle" and not run.error]
    passed = sum(run.passed for run in oracle_runs)
    if oracle_runs and passed == 0:
        first = oracle_runs[0]
        report(
            ORACLE_FAILS,
            Hit(
                f"oracle failed in all {len(oracle_runs)} run(s): {_describe_failure(first)}",
                _hit_location(ctx, first.stage),
            ),
        )
    elif 0 < passed < len(oracle_runs):
        report(
            FLAKY,
            Hit(
                f"oracle passed {passed} of {len(oracle_runs)} identical runs",
                _hit_location(ctx, "tests"),
            ),
        )

    for run in runs:
        if run.agent == "null" and not run.error and run.passed:
            report(
                NULL_AGENT_PASSES,
                Hit(
                    "tests pass on the untouched environment (null agent)",
                    _hit_location(ctx, "tests"),
                ),
            )

    findings.sort(key=Finding.sort_key)
    return TaskResult(root=root, task_id=ctx.task_id, findings=findings, runs=runs, notes=notes)


def _mutate(
    ctx: TaskContext,
    backend: Backend,
    timeouts: PhaseTimeouts,
    limit: int,
    runs: list[RunResult],
    notes: list[str],
    report: Callable[[RuleInfo, Hit], None],
) -> None:
    """Run the mutation checks, but only on a task whose plain runs were sound."""
    if not any(ctx.settings.is_enabled(info.id) for info in MUTATION_RULES):
        return
    oracle = [run for run in runs if run.agent == "oracle"]
    if any(run.error for run in runs) or not oracle or not all(run.passed for run in oracle):
        notes.append("mutations skipped: the oracle must pass every run first")
        return
    if any(run.agent == "null" and run.passed for run in runs):
        notes.append("mutations skipped: the null agent already passes")
        return
    outcome = run_mutations(ctx, backend, timeouts, limit)
    runs.extend(outcome.runs)
    if outcome.note:
        report(CANNOT_VERIFY, Hit(f"mutations could not run: {outcome.note}"))
    for info, hit in outcome.hits:
        report(info, hit)
    ran = sum(run.agent == "mutant" for run in outcome.runs)
    seconds = sum(run.duration for run in outcome.runs)
    summary = f"mutations: {ran} run, {len(outcome.hits)} survived, {seconds:.1f}s"
    if outcome.skipped:
        summary += f"; {outcome.skipped} more skipped (mutation-limit {limit})"
    notes.append(summary)
