"""Runtime verification: run the oracle and a null agent, and detect flaky graders."""

from agent_task_lint.verify.base import Backend, PhaseTimeouts
from agent_task_lint.verify.docker import DockerBackend
from agent_task_lint.verify.local import LocalBackend
from agent_task_lint.verify.runner import verify_task

__all__ = ["Backend", "DockerBackend", "LocalBackend", "PhaseTimeouts", "verify_task"]


def make_backend(name: str) -> Backend:
    if name == "local":
        return LocalBackend()
    if name == "docker":
        return DockerBackend()
    raise ValueError(f"unknown backend {name!r} (expected 'local' or 'docker')")
