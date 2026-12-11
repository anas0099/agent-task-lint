"""ATL2xx: hidden material (tests, oracle, answers) reachable by the agent."""

from __future__ import annotations

import os
import posixpath
import re
from collections.abc import Callable, Iterator
from pathlib import Path

from agent_task_lint.analysis.files import TextFile, read_text, sha256_file, similarity
from agent_task_lint.model import Family, Hit, Severity
from agent_task_lint.registry import rule
from agent_task_lint.task import Artifact, TaskContext, is_test_filename

_SUSPICIOUS = re.compile(
    r"^(solve|solutions?|oracle|answers?|expected|golden|ground[_-]?truth)([._-].*)?$", re.I
)
# Names that mark a file as an answer or reference wherever the word appears.
_ANSWER_NAME = re.compile(
    r"(^|[_.-])(expected|golden|reference|answers?|oracle|truth|ground[_-]?truth|solutions?|"
    r"solved)([_.-]|$)",
    re.I,
)
# Dependency manifests and lock files: shared between the agent's image and the
# verifier image on purpose, never grading logic.
MANIFEST_FILES = frozenset(
    {
        "package.json",
        "package-lock.json",
        "npm-shrinkwrap.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "pnpm-workspace.yaml",
        "bun.lock",
        "bun.lockb",
        "pyproject.toml",
        "uv.lock",
        "poetry.lock",
        "pipfile",
        "pipfile.lock",
        "setup.py",
        "setup.cfg",
        "cargo.toml",
        "cargo.lock",
        "go.mod",
        "go.sum",
        "gemfile",
        "gemfile.lock",
        "composer.json",
        "composer.lock",
        "environment.yml",
        "environment.yaml",
        "tsconfig.json",
    }
)
_JS_SUFFIXES = frozenset({".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx"})
_CODE_SUFFIXES = _JS_SUFFIXES | frozenset(
    [
        ".rb",
        ".go",
        ".rs",
        ".java",
        ".kt",
        ".scala",
        ".c",
        ".h",
        ".cc",
        ".cpp",
        ".hpp",
        ".cs",
        ".php",
        ".pl",
        ".lua",
        ".r",
        ".jl",
        ".swift",
        ".bas",
        ".cls",
        ".frm",
        ".vb",
        ".sage",
        ".ml",
        ".hs",
        ".ex",
        ".exs",
    ]
)
_PY_GRADER = re.compile(
    r"^\s*(import|from)\s+(pytest|unittest|rewardkit)\b|^\s*def test_|^\s*@(\w+\.)?criterion\b",
    re.M,
)
_JS_GRADER = re.compile(r"\b(describe|it|test)\s*\(\s*['\"`]|\bexpect\s*\(")
_SH_GRADER = re.compile(r"\b(pytest|py\.test|unittest)\b|reward\.txt|/logs/verifier")
_TEST_STEM = re.compile(r"(^|[_.-])(tests?|spec)([_.-]|$)", re.I)
_GRADER_STEM = re.compile(
    r"(^|[_.-])(checks?|checkers?|verify|verifier|grade|grader|grading|score|scorer|scoring|"
    r"judge|evaluate|evaluator)([_.-]|$)",
    re.I,
)


def is_manifest(name: str) -> bool:
    lower = name.lower()
    return lower in MANIFEST_FILES or (lower.startswith("requirements") and lower.endswith(".txt"))


def is_grader_logic(file: TextFile) -> bool:
    """Is a tests/ file code that grades, as opposed to data, assets or a copy of the
    agent's starting code kept for a separate verifier image?"""
    name, suffix = file.path.name, file.path.suffix.lower()
    if is_manifest(name):
        return False
    is_code = suffix in _CODE_SUFFIXES or suffix in (".py", ".sh", ".bash")
    if is_code and _GRADER_STEM.search(file.path.stem):
        return True
    if suffix == ".py":
        return is_test_filename(name) or name == "conftest.py" or bool(_PY_GRADER.search(file.text))
    if suffix in _JS_SUFFIXES:
        return (
            bool(re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name))
            or "__tests__/" in file.rel
            or bool(_JS_GRADER.search(file.text))
        )
    if suffix in (".sh", ".bash"):
        return bool(_SH_GRADER.search(file.text))
    if suffix in _CODE_SUFFIXES:
        return bool(_TEST_STEM.search(file.path.stem))
    return False


def short(value: object, limit: int = 24) -> str:
    text = str(value)
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _meaningful_length(text: str) -> int:
    return len(re.sub(r"\s+", "", text))


@rule(
    "ATL201",
    "dockerfile-copies-hidden-files",
    Severity.ERROR,
    Family.LEAKAGE,
    summary="The Dockerfile COPYs or ADDs the tests or solution directory (or the whole task "
    "directory) into the agent's image.",
    rationale="Anything baked into the image is readable by the agent. A copied test file "
    "hands over the expected outputs; a copied oracle hands over the answer.",
    hint="Keep tests/ and solution/ out of the image; the harness should copy tests in only "
    "after the agent finishes.",
)
def dockerfile_copies_hidden(ctx: TaskContext) -> Iterator[Hit]:
    if not ctx.dockerfile:
        return
    layout = ctx.layout
    hidden_dirs = {Path(layout.tests).name, Path(layout.solution).name}
    hidden_files = {Path(layout.solve_script).name, Path(layout.test_script).name}
    hidden_files |= {p.name for p in ctx.test_files if is_test_filename(p.name)}
    root_context = posixpath.normpath(layout.docker_context) == "."
    for ins in ctx.dockerfile:
        if ins.keyword not in ("COPY", "ADD") or "from" in ins.flags or len(ins.args) < 2:
            continue
        for source in ins.args[:-1]:
            norm = posixpath.normpath(source)
            parts = [p for p in norm.split("/") if p not in ("", ".", "..")]
            if root_context and norm in (".", "*") and not _dockerignored(ctx, hidden_dirs):
                yield Hit(
                    f"{ins.keyword} {source} copies the whole task directory, including "
                    f"{', '.join(sorted(hidden_dirs))}, into the image",
                    ctx.dockerfile_path,
                    ins.line,
                    1,
                )
                continue
            leaked = [p for p in parts if p in hidden_dirs] or (
                [parts[-1]] if parts and parts[-1] in hidden_files else []
            )
            if leaked:
                yield Hit(
                    f"{ins.keyword} {source} puts hidden grading material ({leaked[0]}) "
                    "into the agent's image",
                    ctx.dockerfile_path,
                    ins.line,
                    1,
                )


def _dockerignored(ctx: TaskContext, names: set[str]) -> bool:
    text = read_text(ctx.root / ".dockerignore")
    if not text:
        return False
    entries = {line.strip().strip("/") for line in text.splitlines() if line.strip()}
    return names <= entries


def _same_place(env_rel: str, target: str) -> bool:
    return env_rel == target or posixpath.basename(env_rel) == posixpath.basename(target)


def _compare_hits(
    ctx: TaskContext,
    candidates: list[tuple[str, str, str, bool]],
    unchanged_ok: bool = False,
    shipped: frozenset[Path] = frozenset(),
) -> Iterator[Hit]:
    """Compare environment files with hidden files.

    ``candidates`` holds (description, target path, text, allow_same_place).
    ``allow_same_place`` exempts near-identical files at the same path, which is what
    an oracle that patches an environment file is expected to produce.
    ``unchanged_ok`` also exempts *identical* files at the same place (an oracle
    that carries a file it does not change), except answer-named files.
    ``shipped`` environment files are only compared with test files and
    answer-named files, which stay hidden even when the author ships a copy.
    """
    threshold = ctx.settings.similarity_threshold
    for env_file in ctx.environment_text_files:
        if env_file.path == ctx.dockerfile_path:
            continue
        for description, target, text, allow_same_place in candidates:
            if _meaningful_length(text) < 40:
                continue
            if env_file.path in shipped and not _never_shipped(posixpath.basename(target)):
                continue
            same_place = _same_place(env_file.rel, target)
            if env_file.text == text:
                if (
                    unchanged_ok
                    and allow_same_place
                    and same_place
                    and not _ANSWER_NAME.search(posixpath.basename(target))
                ):
                    continue
                yield Hit(
                    f"{ctx.layout.environment}/{env_file.rel} is identical to {description}",
                    env_file.path,
                    1,
                )
                break
            if same_place and allow_same_place:
                continue
            ratio = similarity(env_file.text, text)
            if ratio >= threshold:
                yield Hit(
                    f"{ctx.layout.environment}/{env_file.rel} is {ratio:.0%} similar to "
                    f"{description}",
                    env_file.path,
                    1,
                )
                break


@rule(
    "ATL202",
    "environment-contains-solution",
    Severity.ERROR,
    Family.LEAKAGE,
    summary="A file in the environment is identical or near-identical to the oracle script, "
    "a file in solution/, or a file that solve.sh writes with a heredoc.",
    rationale="If the answer is already on disk the agent can copy it, and a null agent "
    "may pass outright. A solution file identical to the environment file at the same "
    "place is the oracle carrying a file it does not change; that is only reported when "
    "the oracle changes nothing at all (the environment already holds the fix) or the "
    "file is named like an answer.",
    hint="Remove the file from environment/, or make the environment hold the broken "
    "starting state rather than the fixed one.",
)
def environment_contains_solution(ctx: TaskContext) -> Iterator[Hit]:
    unchanged_ok = _oracle_changes_something(ctx)
    candidates: list[tuple[str, str, str, bool]] = []
    for artifact in ctx.solution_artifacts:
        source = ctx.rel(artifact.source)
        if artifact.line == 1 and artifact.source.suffix in (".sh", ".bash"):
            candidates.append(
                (f"the oracle script {source}", artifact.target, artifact.text, False)
            )
        elif artifact.line == 1:
            candidates.append((f"the solution file {source}", artifact.target, artifact.text, True))
        else:
            description = f"the file {source}:{artifact.line} writes to {artifact.target}"
            candidates.append((description, artifact.target, artifact.text, True))
    yield from _compare_hits(ctx, candidates, unchanged_ok)

    def carried(env_path: Path, hidden_path: Path) -> bool:
        return (
            unchanged_ok
            and env_path.name == hidden_path.name
            and not _ANSWER_NAME.search(hidden_path.name)
        )

    yield from _binary_matches(ctx, ctx.solution_files, "solution", carried)


def _is_oracle_script(artifact: Artifact) -> bool:
    return artifact.line == 1 and artifact.source.suffix in (".sh", ".bash")


def _oracle_changes_something(ctx: TaskContext) -> bool:
    """Does at least one file the oracle delivers differ from the environment file at
    the same place (or have no counterpart there)? The oracle script itself does not
    count, and neither does an oracle that delivers no files (one that only runs
    commands)."""
    env_text: dict[str, list[TextFile]] = {}
    for env_file in ctx.environment_text_files:
        env_text.setdefault(env_file.path.name, []).append(env_file)
    deliverables = [a for a in ctx.solution_artifacts if not _is_oracle_script(a)]
    for artifact in deliverables:
        same = env_text.get(posixpath.basename(artifact.target), [])
        if not any(f.text == artifact.text for f in same):
            return True
    env_binary: dict[str, set[str]] = {}
    for path in ctx.environment_files:
        if read_text(path) is None:
            env_binary.setdefault(path.name, set()).add(sha256_file(path) or "")
    for path in ctx.solution_files:
        if read_text(path) is None and sha256_file(path) not in env_binary.get(path.name, set()):
            return True
    return False


def _binary_matches(
    ctx: TaskContext,
    hidden: list[Path],
    what: str,
    exempt: Callable[[Path, Path], bool] | None = None,
) -> Iterator[Hit]:
    env_binary = [p for p in ctx.environment_files if read_text(p) is None]
    if not env_binary:
        return
    digests = {}
    for path in hidden:
        if read_text(path) is None:
            digest = sha256_file(path)
            if digest:
                digests[digest] = path
    for path in env_binary:
        match = digests.get(sha256_file(path) or "")
        if match is not None and not (exempt and exempt(path, match)):
            yield Hit(
                f"{ctx.rel(path)} is byte-identical to the {what} file {ctx.rel(match)}",
                path,
            )


@rule(
    "ATL203",
    "environment-contains-tests",
    Severity.ERROR,
    Family.LEAKAGE,
    summary="A file in the environment is identical or near-identical to a hidden test file "
    "that grades (test code, checkers) or holds expected answers.",
    rationale="Visible copies of the grader reveal exactly which outputs are checked, "
    "which invites special-casing instead of solving. Data, assets, dependency manifests and "
    "copies of the agent's starting code that tests/ keeps for a separate verifier image "
    "are inputs the agent already has, so they are not compared. Neither is a checker the "
    "Dockerfile COPYs by its own name, which the author ships on purpose; a copy of the test "
    "suite itself or of a file of answers is reported even then.",
    hint="Remove the copy from environment/. Ship separate, smaller public examples if the "
    "agent needs them.",
)
def environment_contains_tests(ctx: TaskContext) -> Iterator[Hit]:
    candidates = [
        (f"the hidden test file {ctx.rel(f.path)}", f.rel, f.text, False)
        for f in ctx.test_text_files
        if is_grader_logic(f) or (not is_manifest(f.path.name) and _ANSWER_NAME.search(f.path.name))
    ]
    yield from _compare_hits(ctx, candidates, shipped=_copied_by_name(ctx))

    def not_an_answer(env_path: Path, hidden_path: Path) -> bool:
        return not _ANSWER_NAME.search(hidden_path.name)

    yield from _binary_matches(ctx, ctx.test_files, "test", not_an_answer)


def _never_shipped(name: str) -> bool:
    """Hidden files whose visible copy is reported even when shipped on purpose: the
    test suite itself (every assertion it makes) and files of answers."""
    return bool(
        is_test_filename(name)
        or re.search(r"\.(test|spec)\.[cm]?[jt]sx?$", name)
        or _ANSWER_NAME.search(name)
    )


def _copied_by_name(ctx: TaskContext) -> frozenset[Path]:
    """Environment files the Dockerfile COPYs or ADDs by their own name
    (``COPY check_routing.py /app/check_routing.py``): shipped to the agent on
    purpose, unlike files swept in by ``COPY . /app``."""
    if not ctx.dockerfile:
        return frozenset()
    named: set[str] = set()
    for ins in ctx.dockerfile:
        if ins.keyword not in ("COPY", "ADD") or "from" in ins.flags or len(ins.args) < 2:
            continue
        for source in ins.args[:-1]:
            if any(ch in source for ch in "*?[$") or "://" in source:
                continue
            named.add(posixpath.normpath(posixpath.join(ctx.layout.docker_context, source)))
    return frozenset(f.path for f in ctx.environment_text_files if ctx.rel(f.path) in named)


@rule(
    "ATL204",
    "expected-answer-in-environment",
    Severity.WARNING,
    Family.LEAKAGE,
    summary="An answer-like literal the tests expect (a hash, token or precise number) "
    "appears in a file the agent can read.",
    rationale="Precise expected values have no business in the agent's inputs; finding one "
    "there usually means a stale output or notes file leaked the answer.",
    hint="Delete or regenerate the file so the expected value is not present, or state the "
    "value in instruction.md if it is meant to be given.",
)
def expected_answer_in_environment(ctx: TaskContext) -> Iterator[Hit]:
    instruction = ctx.instruction_corpus
    for literal in ctx.literals.answers:
        value = literal.value
        if isinstance(value, str):
            if instruction.contains_text(value):
                continue
            pattern = re.compile(re.escape(value), re.I)
        else:
            if instruction.contains_number(value):
                continue
            pattern = re.compile(r"(?<![\d.])" + re.escape(repr(value)) + r"(?![\d])")
        for env_file in ctx.environment_text_files:
            line = env_file.line_matching(pattern)
            if line is not None:
                yield Hit(
                    f"{ctx.layout.environment}/{env_file.rel} contains {short(value)!r}, which "
                    f"{ctx.rel(literal.path)}:{literal.line} expects as an answer",
                    env_file.path,
                    line,
                )


@rule(
    "ATL205",
    "git-history-in-environment",
    Severity.ERROR,
    Family.LEAKAGE,
    summary="The environment contains a .git directory or file.",
    rationale="Git history can hold the original, fixed version of the code or the "
    "commit that introduced the planted bug. `git log -p` is an answer key.",
    hint="Remove .git from environment/, or copy a clean export (git archive) instead.",
)
def git_history_in_environment(ctx: TaskContext) -> Iterator[Hit]:
    root = ctx.environment_dir
    if not root.is_dir():
        return
    for current, dirs, files in os.walk(root):
        if ".git" in dirs or ".git" in files:
            path = Path(current) / ".git"
            yield Hit(f"{ctx.rel(path)} exposes version control history to the agent", path)
        dirs[:] = sorted(d for d in dirs if d != ".git")


@rule(
    "ATL206",
    "suspicious-filename-in-environment",
    Severity.WARNING,
    Family.LEAKAGE,
    summary="A file or folder in the environment is named like an answer: solve.sh, "
    "solution.py, expected_output.txt, answers.json, golden/...",
    rationale="Files named like answers usually are answers, left behind while authoring the task.",
    hint="Delete the file, or rename it if it is a legitimate input.",
)
def suspicious_filename(ctx: TaskContext) -> Iterator[Hit]:
    for path in ctx.environment_files:
        if path == ctx.dockerfile_path:
            continue
        rel = ctx.environment_rel(path)
        for part in rel.split("/"):
            if _SUSPICIOUS.match(part):
                yield Hit(
                    f"{ctx.layout.environment}/{rel} looks like an answer file ({part!r})",
                    path,
                )
                break
