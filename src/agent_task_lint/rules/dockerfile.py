"""ATL5xx: Dockerfile and dependency hygiene for reproducible, leak-free environments."""

from __future__ import annotations

import posixpath
import re
from collections.abc import Iterator
from pathlib import Path

from agent_task_lint.analysis.dockerfile import Instruction, parse_from, run_command
from agent_task_lint.analysis.files import TextFile, read_text
from agent_task_lint.analysis.shell import (
    apt_spec_is_pinned,
    find_apt_install,
    find_pip_install,
    join_continuations,
    pip_spec_is_pinned,
    requirement_lines,
    runs_test_suite,
    split_commands,
)
from agent_task_lint.model import Family, Hit, Severity
from agent_task_lint.registry import rule
from agent_task_lint.task import TaskContext

_SECRET_NAME = re.compile(
    r"(^|_)(API_?KEY|ACCESS_?KEY|SECRET(_KEY)?|TOKEN|PASSWORD|PASSWD|CREDENTIALS?"
    r"|PRIVATE_?KEY|AUTH(_TOKEN)?)($|_)",
    re.I,
)
_SECRET_VALUE = re.compile(
    r"(AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{36}|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|sk-[A-Za-z0-9_-]{20,}|-----BEGIN [A-Z ]*PRIVATE KEY-----)"
)
_PIPE_TO_SHELL = re.compile(r"\b(curl|wget)\b[^|]*\|\s*(sudo\s+)?(ba|z)?sh\b")


def _runs(ctx: TaskContext) -> Iterator[tuple[Instruction, str]]:
    for ins in ctx.dockerfile or []:
        if ins.keyword == "RUN":
            yield ins, run_command(ins)


@rule(
    "ATL501",
    "unpinned-base-image",
    Severity.WARNING,
    Family.DOCKERFILE,
    summary="A FROM line uses no tag or the `latest` tag (and no digest).",
    rationale="The image changes under you. A task that passed its oracle last month can "
    "break, or get easier, without a single file changing.",
    hint="Pin a specific tag such as python:3.12-slim-bookworm, ideally with an @sha256 digest.",
)
def unpinned_base_image(ctx: TaskContext) -> Iterator[Hit]:
    stages: set[str] = set()
    for ins in ctx.dockerfile or []:
        if ins.keyword != "FROM":
            continue
        image = parse_from(ins)
        if image is None:
            continue
        name = image.image
        if image.alias:
            stages.add(image.alias.lower())
        if name.lower() in stages or name == "scratch" or "$" in name:
            continue
        if image.digest:
            continue
        if image.tag is None:
            yield Hit(
                f"base image `{name}` has no tag (defaults to latest)",
                ctx.dockerfile_path,
                ins.line,
            )
        elif image.tag == "latest":
            yield Hit(
                f"base image `{name}:latest` is a moving target", ctx.dockerfile_path, ins.line
            )


@rule(
    "ATL502",
    "unpinned-apt-packages",
    Severity.INFO,
    Family.DOCKERFILE,
    summary="apt-get/apt install without `package=version` pins.",
    rationale="Unpinned system packages drift with the distribution mirror, so rebuilding "
    "the image later can change tool behavior.",
    hint="Pin versions (`curl=7.88.1-10+deb12u5`) or rely on a pinned, digest-locked base image.",
)
def unpinned_apt(ctx: TaskContext) -> Iterator[Hit]:
    for ins, command in _runs(ctx):
        loose: list[str] = []
        for tokens in split_commands(command):
            install = find_apt_install(tokens)
            if install:
                loose += [p for p in install.packages if not apt_spec_is_pinned(p)]
        if loose:
            yield Hit(
                f"apt packages without versions: {', '.join(loose)}", ctx.dockerfile_path, ins.line
            )


def _requirements_file(ctx: TaskContext, name: str, base: Path) -> TextFile | None:
    candidates = [base / name, base / posixpath.basename(name)]
    rel = ctx.workspace_rel(name)
    if rel:
        candidates.insert(0, base / rel)
    for path in candidates:
        text = read_text(path)
        if text is not None and path.is_file():
            return TextFile(path, ctx.rel(path), text)
    return None


def _pip_hits(ctx: TaskContext, command: str, where: Path, line: int, base: Path) -> Iterator[Hit]:
    loose: list[str] = []
    for tokens in split_commands(command):
        install = find_pip_install(tokens)
        if install is None:
            continue
        loose += [p for p in install.packages if not pip_spec_is_pinned(p)]
        for name in install.requirement_files:
            requirements = _requirements_file(ctx, name, base)
            if requirements is None:
                continue
            for number, spec in requirement_lines(requirements.text):
                if not pip_spec_is_pinned(spec):
                    yield Hit(
                        f"requirement {spec!r} has no exact version", requirements.path, number
                    )
    if loose:
        yield Hit(f"pip packages without exact versions: {', '.join(loose)}", where, line)


@rule(
    "ATL503",
    "unpinned-pip-packages",
    Severity.WARNING,
    Family.DOCKERFILE,
    summary="pip install (in the Dockerfile, a requirements file it uses, or a test script) "
    "without `==` pins.",
    rationale="A new release of a dependency can break the oracle or the grader overnight; "
    "unpinned grader dependencies are a common cause of tasks that silently rot.",
    hint="Pin exact versions (`pytest==8.3.4`) or install from a lock file.",
)
def unpinned_pip(ctx: TaskContext) -> Iterator[Hit]:
    for ins, command in _runs(ctx):
        yield from _pip_hits(ctx, command, ctx.dockerfile_path, ins.line, ctx.environment_dir)
    for script in ctx.shell_scripts:
        for number, line in join_continuations(script.text):
            if not line.strip().startswith("#"):
                yield from _pip_hits(ctx, line, script.path, number, ctx.tests_dir)


@rule(
    "ATL504",
    "secret-in-image",
    Severity.ERROR,
    Family.DOCKERFILE,
    summary="ENV or ARG that looks like a credential (by name or by token format).",
    rationale="ENV values and build args are stored in image layers and history. Anyone, "
    "including the agent, can read them with `env` or `docker history`.",
    hint="Use BuildKit secrets (`RUN --mount=type=secret`) or inject credentials at run time.",
)
def secret_in_image(ctx: TaskContext) -> Iterator[Hit]:
    for ins in ctx.dockerfile or []:
        if ins.keyword not in ("ENV", "ARG"):
            continue
        for name, value in _pairs(ins):
            if _SECRET_VALUE.search(value):
                yield Hit(
                    f"{ins.keyword} {name} holds a value that looks like a real credential",
                    ctx.dockerfile_path,
                    ins.line,
                )
            elif (
                _SECRET_NAME.search(name)
                and (ins.keyword == "ARG" or value)
                and not value.startswith("/run/secrets")
            ):
                yield Hit(
                    f"{ins.keyword} {name} looks like a secret baked into the image",
                    ctx.dockerfile_path,
                    ins.line,
                )


def _pairs(ins: Instruction) -> list[tuple[str, str]]:
    value = ins.value.strip()
    if ins.keyword == "ENV" and "=" not in value.split(" ", 1)[0]:
        name, _, rest = value.partition(" ")
        return [(name, rest.strip())]
    pairs: list[tuple[str, str]] = []
    for token in re.findall(r"""[^\s=]+(?:=(?:"[^"]*"|'[^']*'|\S*))?""", value):
        name, _, raw = token.partition("=")
        pairs.append((name, raw.strip("'\"")))
    return pairs


@rule(
    "ATL505",
    "tests-run-at-build",
    Severity.ERROR,
    Family.DOCKERFILE,
    summary="A RUN step executes pytest, the test script or the oracle while building the "
    "agent's image.",
    rationale="Running the grader at build time means the tests (and often their expected "
    "outputs) are inside the image; running the oracle means the solved state ships to the agent.",
    hint="Run tests and the oracle only in the verification phase, never in the image build.",
)
def tests_run_at_build(ctx: TaskContext) -> Iterator[Hit]:
    for ins, command in _runs(ctx):
        for tokens in split_commands(command):
            what = runs_test_suite(tokens)
            if what:
                yield Hit(f"image build runs {what}", ctx.dockerfile_path, ins.line)
                break


@rule(
    "ATL506",
    "unverified-remote-content",
    Severity.WARNING,
    Family.DOCKERFILE,
    summary="ADD of a remote URL without --checksum, or curl/wget piped into a shell.",
    rationale="Remote content can change or disappear, so the environment is neither "
    "reproducible nor auditable.",
    hint="Vendor the file into environment/, or use `ADD --checksum=sha256:...`.",
)
def unverified_remote(ctx: TaskContext) -> Iterator[Hit]:
    for ins in ctx.dockerfile or []:
        if ins.keyword == "ADD" and "checksum" not in ins.flags:
            for source in ins.args[:-1]:
                if source.startswith(("http://", "https://")):
                    yield Hit(f"ADD {source} has no --checksum", ctx.dockerfile_path, ins.line)
        elif ins.keyword == "RUN" and _PIPE_TO_SHELL.search(run_command(ins)):
            yield Hit("remote script piped straight into a shell", ctx.dockerfile_path, ins.line)
