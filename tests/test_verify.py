"""Runtime verification with the local backend, and the Docker backend with a fake runner."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from agent_task_lint.config import Settings
from agent_task_lint.verify import DockerBackend, LocalBackend, verify_task

from helpers import FIXTURES, ids, read_fixture

CLEAN_SOLVE = read_fixture("clean-task/solution/solve.sh")


def verify(root: Path, **kwargs):
    return verify_task(root, Settings(), LocalBackend(), **kwargs)


def test_clean_task_passes_verification() -> None:
    result = verify(FIXTURES / "clean-task", repeat=2)
    assert result.findings == []
    assert [run.passed for run in result.runs] == [True, True, False]
    assert [run.agent for run in result.runs] == ["oracle", "oracle", "null"]


def test_null_agent_passing_is_reported() -> None:
    result = verify(FIXTURES / "null-agent-passes", repeat=1)
    assert ids(result.findings) == {"ATL602"}
    assert result.runs[-1].agent == "null" and result.runs[-1].passed


def test_flaky_tests_are_reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ATL_FIXTURE_STATE", str(tmp_path))
    result = verify(FIXTURES / "flaky-tests", repeat=3)
    assert ids(result.findings) == {"ATL603"}
    oracle = [run.passed for run in result.runs if run.agent == "oracle"]
    assert oracle == [True, False, True]
    (finding,) = result.findings
    assert "passed 2 of 3" in finding.message


def test_failing_oracle_is_reported(make_task) -> None:
    root = make_task({"solution/solve.sh": CLEAN_SOLVE.replace('"INFO", ', "")})
    result = verify(root, repeat=2)
    assert ids(result.findings) == {"ATL601"}
    (finding,) = result.findings
    assert "tests exited" in finding.message
    assert all(run.stage == "tests" for run in result.runs)


def test_crashing_solve_script_is_reported(make_task) -> None:
    root = make_task({"solution/solve.sh": "#!/usr/bin/env bash\nexit 7\n"})
    result = verify(root, repeat=1, null_agent=False)
    (finding,) = result.findings
    assert finding.rule_id == "ATL601"
    assert "solve.sh exited with code 7" in finding.message
    assert finding.path is not None and finding.path.name == "solve.sh"


def test_solve_timeout_is_reported(make_task) -> None:
    root = make_task({"solution/solve.sh": "#!/usr/bin/env bash\nsleep 5\n"})
    result = verify(root, repeat=1, null_agent=False, timeout=0.5)
    (finding,) = result.findings
    assert finding.rule_id == "ATL601" and "timed out" in finding.message
    assert result.runs[0].timed_out


def test_missing_oracle_cannot_be_verified() -> None:
    result = verify(FIXTURES / "broken-structure")
    assert ids(result.findings) == {"ATL604"}
    assert result.runs == []


def test_runs_are_isolated_from_each_other(make_task) -> None:
    """Each run gets a fresh copy of the environment; the source tree is never touched."""
    root = make_task()
    before = sorted(p.relative_to(root) for p in root.rglob("*"))
    verify(root, repeat=2)
    assert sorted(p.relative_to(root) for p in root.rglob("*")) == before


# Docker backend -----------------------------------------------------------------


class FakeDocker:
    """Records docker invocations and answers like a daemon whose tests pass after the oracle."""

    def __init__(self, info_code: int = 0, build_code: int = 0) -> None:
        self.calls: list[list[str]] = []
        self.info_code = info_code
        self.build_code = build_code
        self.solved: set[str] = set()

    def __call__(self, command, timeout=None):
        command = list(command)
        self.calls.append(command)
        verb = command[1]
        code = 0
        if verb == "info":
            code = self.info_code
        elif verb == "build":
            code = self.build_code
        elif verb == "exec":
            container = command[command.index("ATL_SOLUTION_DIR=/solution") + 1]
            if "/solution/solve.sh" in command:
                self.solved.add(container)
            elif "/tests/test.sh" in command:
                code = 0 if container in self.solved else 1
        return subprocess.CompletedProcess(command, code, stdout="", stderr=None)


def test_docker_backend_command_sequence() -> None:
    fake = FakeDocker()
    backend = DockerBackend(runner=fake)
    root = FIXTURES / "clean-task"
    result = verify_task(root, Settings(), backend, repeat=1)
    assert result.findings == []
    verbs = [call[1] for call in fake.calls]
    assert verbs[:2] == ["info", "build"]
    assert verbs.count("build") == 1, "image is built once per task"
    assert verbs[-1] == "rmi"
    build = fake.calls[1]
    assert build[build.index("-f") + 1].endswith("environment/Dockerfile")
    # Oracle run: start, copy solution, run solve.sh, copy tests, run tests, remove.
    oracle = verbs[2:8]
    assert oracle == ["run", "cp", "exec", "cp", "exec", "rm"]
    copy_solution, copy_tests = fake.calls[3], fake.calls[5]
    assert copy_solution[-1].endswith(":/solution")
    assert copy_tests[-1].endswith(":/tests")
    assert fake.calls.index(copy_tests) > fake.calls.index(copy_solution) + 1
    # Null agent run never copies the solution.
    null = verbs[8:12]
    assert null == ["run", "cp", "exec", "rm"]
    assert fake.calls[9][-1].endswith(":/tests")


def test_docker_backend_reports_null_agent_pass() -> None:
    class AlwaysPass(FakeDocker):
        def __call__(self, command, timeout=None):
            super().__call__(command, timeout)
            return subprocess.CompletedProcess(command, 0, stdout="", stderr=None)

    result = verify_task(
        FIXTURES / "clean-task", Settings(), DockerBackend(runner=AlwaysPass()), repeat=1
    )
    assert ids(result.findings) == {"ATL602"}


def test_docker_unavailable_is_reported() -> None:
    backend = DockerBackend(runner=FakeDocker(info_code=1))
    result = verify_task(FIXTURES / "clean-task", Settings(), backend)
    (finding,) = result.findings
    assert finding.rule_id == "ATL604"
    assert "not reachable" in finding.message


def test_docker_build_failure_is_reported() -> None:
    backend = DockerBackend(runner=FakeDocker(build_code=1))
    result = verify_task(FIXTURES / "clean-task", Settings(), backend, repeat=2)
    assert ids(result.findings) == {"ATL604"}
    assert all(run.error == "docker build failed" for run in result.runs)
