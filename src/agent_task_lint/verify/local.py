"""Local backend: run a task in a temporary directory, without containers.

Useful for tasks whose environment is just files plus a Python toolchain, and for
testing graders quickly. The environment directory is copied into a fresh
workspace for every run, so runs cannot contaminate each other. Tests are copied
in only after the agent phase, mirroring how a containerized harness works.

The workspace location is exported as ``ATL_WORKDIR`` (and tests as
``ATL_TESTS_DIR``, the oracle as ``ATL_SOLUTION_DIR``), so tasks can write
``Path(os.environ.get("ATL_WORKDIR", "/app"))`` and run under both backends.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from agent_task_lint.model import RunResult
from agent_task_lint.task import TaskContext
from agent_task_lint.verify.base import HOOK_TIMEOUT, Hooks, PhaseTimeouts, relative_to, tail

_EXCLUDE = shutil.ignore_patterns("Dockerfile", ".dockerignore", ".git", "__pycache__")


class LocalBackend:
    name = "local"

    def __init__(self, keep_workdirs: bool = False) -> None:
        self.keep_workdirs = keep_workdirs
        self.kept: list[Path] = []

    def unavailable_reason(self) -> str | None:
        if shutil.which("bash") is None:
            return "bash is not on PATH"
        return None

    def close(self, ctx: TaskContext) -> None:
        return None

    def _env(self, workspace: Path, tests: Path, solution: Path) -> dict[str, str]:
        env = dict(os.environ)
        python_bin = str(Path(sys.executable).parent)
        env["PATH"] = python_bin + os.pathsep + env.get("PATH", "")
        env.update(
            ATL_WORKDIR=str(workspace),
            ATL_TESTS_DIR=str(tests),
            ATL_SOLUTION_DIR=str(solution),
            ATL_PYTHON=sys.executable,
            PYTHONDONTWRITEBYTECODE="1",
        )
        return env

    def test_command(self, ctx: TaskContext, tests: Path) -> list[str]:
        script = relative_to(ctx.test_script, ctx.tests_dir)
        if ctx.test_script.is_file() and script is not None:
            return ["bash", str(tests / script)]
        return [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", str(tests)]

    def run(
        self,
        ctx: TaskContext,
        *,
        oracle: bool,
        label: str,
        timeouts: PhaseTimeouts,
        hooks: Hooks | None = None,
    ) -> RunResult:
        agent = "oracle" if oracle else "null"
        started = time.monotonic()
        root = Path(tempfile.mkdtemp(prefix="atl-"))
        workspace, tests, solution = root / "workspace", root / "tests", root / "solution"
        scratch = root / "mutation"
        try:
            if ctx.environment_dir.is_dir():
                shutil.copytree(ctx.environment_dir, workspace, ignore=_EXCLUDE)
            else:
                workspace.mkdir()
            env = self._env(workspace, tests, solution)
            output: list[str] = []

            def failed(stage: str, step: _Step, error: str | None = None) -> RunResult:
                return RunResult(
                    label,
                    agent,
                    False,
                    stage,
                    step.code,
                    time.monotonic() - started,
                    step.timed_out,
                    tail("\n".join(output)),
                    error,
                )

            def hook(script: str | None) -> _Step | None:
                if not script:
                    return None
                step = _call(["bash", "-c", script], workspace, env, HOOK_TIMEOUT)
                output.append(step.output)
                return step

            if hooks is not None:
                scratch.mkdir()
                env["ATL_MUTATION_DIR"] = str(scratch)
                for name, text in hooks.files.items():
                    (scratch / name).write_text(text, encoding="utf-8")
                step = hook(hooks.pre_agent)
                if step is not None and step.code != 0:
                    return failed("hook", step, "pre-agent hook failed")
            if oracle:
                shutil.copytree(ctx.solution_dir, solution)
                script = relative_to(ctx.solve_script, ctx.solution_dir) or ctx.solve_script.name
                step = _call(["bash", str(solution / script)], workspace, env, timeouts.agent)
                output.append(step.output)
                if step.timed_out or step.code != 0:
                    return failed("solve", step)
            if hooks is not None:
                step = hook(hooks.post_agent)
                if step is not None and step.code != 0:
                    return failed("hook", step, "post-agent hook failed")
            shutil.copytree(ctx.tests_dir, tests, ignore=_EXCLUDE)
            step = _call(self.test_command(ctx, tests), workspace, env, timeouts.verifier)
            output.append(step.output)
            if hooks is not None:
                hook(hooks.post_tests)
            return RunResult(
                label,
                agent,
                step.code == 0 and not step.timed_out,
                "tests",
                step.code,
                time.monotonic() - started,
                step.timed_out,
                tail("\n".join(output)),
            )
        except OSError as exc:
            return RunResult(
                label, agent, False, "setup", None, time.monotonic() - started, error=str(exc)
            )
        finally:
            if hooks is not None and hooks.collect is not None and scratch.is_dir():
                shutil.copytree(scratch, hooks.collect, dirs_exist_ok=True)
            if self.keep_workdirs:
                self.kept.append(root)
            else:
                shutil.rmtree(root, ignore_errors=True)


class _Step:
    def __init__(self, code: int | None, output: str, timed_out: bool) -> None:
        self.code = code
        self.output = output
        self.timed_out = timed_out


def _call(command: list[str], cwd: Path, env: dict[str, str], timeout: float) -> _Step:
    try:
        completed = subprocess.run(
            command,
            cwd=cwd,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        captured = exc.stdout or ""
        text = captured.decode(errors="replace") if isinstance(captured, bytes) else captured
        return _Step(None, text + f"\n[timed out after {timeout:g}s]", True)
    return _Step(completed.returncode, completed.stdout or "", False)
