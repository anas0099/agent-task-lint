"""Docker backend: build the task image and run each attempt in a fresh container.

Each run starts a container from the built image, copies the oracle in (oracle
runs only) and executes it, then copies the tests in and runs them. Tests never
exist in the container while the agent phase runs. Containers are always removed.

All docker calls go through an injectable ``runner`` so the command sequence can
be tested without a Docker daemon.
"""

from __future__ import annotations

import contextlib
import hashlib
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from collections.abc import Callable, Sequence
from pathlib import Path

from agent_task_lint.model import RunResult
from agent_task_lint.task import TaskContext
from agent_task_lint.verify.base import HOOK_TIMEOUT, Hooks, PhaseTimeouts, relative_to, tail

Runner = Callable[..., "subprocess.CompletedProcess[str]"]

_TESTS_MOUNT = "/tests"
_SOLUTION_MOUNT = "/solution"
_MUTATION_DIR = "/tmp/atl-mutation"


def _default_runner(
    command: Sequence[str], timeout: float | None = None
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        list(command),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=timeout,
        check=False,
    )


class DockerBackend:
    name = "docker"

    def __init__(
        self,
        docker: str = "docker",
        runner: Runner | None = None,
        keep_image: bool = False,
    ) -> None:
        self.docker = docker
        self.runner = runner or _default_runner
        self.keep_image = keep_image
        self._images: dict[str, str] = {}
        self._build_errors: dict[str, str] = {}

    # Helpers -------------------------------------------------------------------

    def _run(self, *args: str, timeout: float | None = None) -> subprocess.CompletedProcess[str]:
        return self.runner([self.docker, *args], timeout=timeout)

    def unavailable_reason(self) -> str | None:
        if self.runner is _default_runner and shutil.which(self.docker) is None:
            return f"`{self.docker}` is not on PATH"
        try:
            result = self._run("info", "--format", "{{.ServerVersion}}", timeout=30)
        except (OSError, subprocess.TimeoutExpired) as exc:
            return f"docker is not usable: {exc}"
        if result.returncode != 0:
            return "the Docker daemon is not reachable (`docker info` failed)"
        return None

    def image_tag(self, ctx: TaskContext) -> str:
        slug = re.sub(r"[^a-z0-9_.-]+", "-", ctx.task_id.lower()).strip("-.") or "task"
        digest = hashlib.sha256(str(ctx.root.resolve()).encode()).hexdigest()[:10]
        return f"atl-verify/{slug}:{digest}"

    def build(self, ctx: TaskContext) -> str | None:
        key = str(ctx.root)
        if key in self._images:
            return self._images[key]
        if key in self._build_errors:
            return None
        tag = self.image_tag(ctx)
        context = ctx.path(ctx.layout.docker_context)
        result = self._run(
            "build", "-t", tag, "-f", str(ctx.dockerfile_path), str(context), timeout=3600
        )
        if result.returncode != 0:
            self._build_errors[key] = tail(result.stdout or "")
            return None
        self._images[key] = tag
        return tag

    def close(self, ctx: TaskContext) -> None:
        tag = self._images.pop(str(ctx.root), None)
        if tag and not self.keep_image:
            self._run("rmi", "-f", tag, timeout=120)

    def test_command(self, ctx: TaskContext) -> list[str]:
        script = relative_to(ctx.test_script, ctx.tests_dir)
        if ctx.test_script.is_file() and script is not None:
            return ["bash", f"{_TESTS_MOUNT}/{script}"]
        return ["python3", "-m", "pytest", "-q", "-p", "no:cacheprovider", _TESTS_MOUNT]

    # Runs ----------------------------------------------------------------------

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
        tag = self.build(ctx)
        if tag is None:
            error = self._build_errors.get(str(ctx.root), "")
            return RunResult(
                label, agent, False, "setup", None, 0.0, output=error, error="docker build failed"
            )
        workdir = ctx.settings.agent_workdir
        name = f"atl-{uuid.uuid4().hex[:12]}"
        env_flags = [
            "-e",
            f"ATL_WORKDIR={workdir}",
            "-e",
            f"ATL_TESTS_DIR={_TESTS_MOUNT}",
            "-e",
            f"ATL_SOLUTION_DIR={_SOLUTION_MOUNT}",
        ]
        if hooks is not None:
            env_flags += ["-e", f"ATL_MUTATION_DIR={_MUTATION_DIR}"]
        output: list[str] = []

        def hook(script: str | None) -> tuple[int | None, bool]:
            if not script:
                return 0, False
            code, text, timed_out = self._exec(
                name, workdir, env_flags, ["bash", "-c", script], HOOK_TIMEOUT
            )
            output.append(text)
            return code, timed_out

        def hook_failed(which: str, code: int | None, timed_out: bool) -> RunResult:
            return RunResult(
                label,
                agent,
                False,
                "hook",
                code,
                time.monotonic() - started,
                timed_out,
                tail("\n".join(output)),
                f"{which} hook failed",
            )

        try:
            started_container = self._run(
                "run",
                "-d",
                "--name",
                name,
                "-w",
                workdir,
                *env_flags,
                tag,
                "sleep",
                "infinity",
                timeout=120,
            )
            if started_container.returncode != 0:
                return RunResult(
                    label,
                    agent,
                    False,
                    "setup",
                    None,
                    time.monotonic() - started,
                    output=tail(started_container.stdout or ""),
                    error="could not start container",
                )
            if hooks is not None:
                with tempfile.TemporaryDirectory(prefix="atl-hooks-") as staging:
                    for file_name, text in hooks.files.items():
                        (Path(staging) / file_name).write_text(text, encoding="utf-8")
                    self._run("cp", staging, f"{name}:{_MUTATION_DIR}", timeout=120)
                code, timed_out = hook(hooks.pre_agent)
                if timed_out or code != 0:
                    return hook_failed("pre-agent", code, timed_out)
            if oracle:
                self._run("cp", str(ctx.solution_dir), f"{name}:{_SOLUTION_MOUNT}", timeout=120)
                script = relative_to(ctx.solve_script, ctx.solution_dir) or ctx.solve_script.name
                code, text, timed_out = self._exec(
                    name,
                    workdir,
                    env_flags,
                    ["bash", f"{_SOLUTION_MOUNT}/{script}"],
                    timeouts.agent,
                )
                output.append(text)
                if timed_out or code != 0:
                    return RunResult(
                        label,
                        agent,
                        False,
                        "solve",
                        code,
                        time.monotonic() - started,
                        timed_out,
                        tail("\n".join(output)),
                    )
            if hooks is not None:
                code, timed_out = hook(hooks.post_agent)
                if timed_out or code != 0:
                    return hook_failed("post-agent", code, timed_out)
            self._run("cp", str(ctx.tests_dir), f"{name}:{_TESTS_MOUNT}", timeout=120)
            code, text, timed_out = self._exec(
                name, workdir, env_flags, self.test_command(ctx), timeouts.verifier
            )
            output.append(text)
            if hooks is not None:
                hook(hooks.post_tests)
            return RunResult(
                label,
                agent,
                code == 0 and not timed_out,
                "tests",
                code,
                time.monotonic() - started,
                timed_out,
                tail("\n".join(output)),
            )
        except OSError as exc:
            return RunResult(
                label, agent, False, "setup", None, time.monotonic() - started, error=str(exc)
            )
        finally:
            if hooks is not None and hooks.collect is not None:
                hooks.collect.mkdir(parents=True, exist_ok=True)
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    self._run("cp", f"{name}:{_MUTATION_DIR}/.", str(hooks.collect), timeout=120)
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                self._run("rm", "-f", name, timeout=120)

    def _exec(
        self,
        name: str,
        workdir: str,
        env_flags: list[str],
        command: list[str],
        timeout: float,
    ) -> tuple[int | None, str, bool]:
        try:
            result = self._run("exec", "-w", workdir, *env_flags, name, *command, timeout=timeout)
        except subprocess.TimeoutExpired:
            return None, f"[timed out after {timeout:g}s]", True
        return result.returncode, result.stdout or "", False
