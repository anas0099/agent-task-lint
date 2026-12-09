"""Mutation testing for graders: does the verdict change when the agent's work does?

``atl verify --mutations`` runs the oracle a few more times, each time breaking one
thing it produced, and expects the tests to fail. A mutation that still passes
means the grader does not really check that part of the work:

* ATL605 (grader-ignores-output): a file the oracle created or changed, and the
  tests mention, is deleted or emptied before the tests run, and they still pass.
* ATL606 (constant-command-passes): a program the oracle built is replaced, for
  one subcommand, by a stub that replays the output of that subcommand's first
  call for every call, and the tests still pass. A grader that calls a command
  once, or always with the same input, accepts a hardcoded implementation.

Everything inside the task environment is done by a small helper script (stdlib
Python, no dependencies) that the backend copies in and runs through
:class:`~agent_task_lint.verify.base.Hooks`. One extra "record" run snapshots the
workspace before and after the oracle and wraps the programs the oracle built
with a recorder, so the planner knows which files changed and which commands the
tests called, with which arguments and outputs.
"""

from __future__ import annotations

import json
import re
import shlex
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from agent_task_lint.config import DEFAULT_MUTATION_LIMIT
from agent_task_lint.model import Hit, RuleInfo, RunResult, Severity
from agent_task_lint.registry import runtime_rule
from agent_task_lint.task import TaskContext
from agent_task_lint.verify.base import Backend, Hooks, PhaseTimeouts

GRADER_IGNORES_OUTPUT = runtime_rule(
    "ATL605",
    "grader-ignores-output",
    Severity.WARNING,
    summary="With `--mutations`: the tests still pass after a file the oracle produced, and "
    "the tests mention, is deleted or emptied.",
    rationale="If removing the agent's output does not change the verdict, the grader is not "
    "checking it, and an agent can score without producing it.",
    hint="Assert on the file's content, not only on its existence, or drop the file from the "
    "task if it does not matter.",
)
CONSTANT_COMMAND_PASSES = runtime_rule(
    "ATL606",
    "constant-command-passes",
    Severity.WARNING,
    summary="With `--mutations`: the tests still pass when a program the oracle built returns "
    "the output of its first call, for one subcommand, on every call.",
    rationale="A grader that calls a command once, or always with the same input, accepts a "
    "hardcoded implementation that ignores its input, for example one that prints the "
    "example from the task's schema.",
    hint="Call the command on more than one input, including a case whose expected output "
    "differs (a negative control), and check each result.",
)

MUTATION_RULES = (GRADER_IGNORES_OUTPUT, CONSTANT_COMMAND_PASSES)
HELPER_NAME = "atl_mutation_helper.py"

# The helper runs inside the task environment, so it may only use the standard
# library and must work on older Pythons than this package requires.
HELPER_SCRIPT = r'''"""agent-task-lint mutation helper: runs inside the task environment."""
import base64
import hashlib
import json
import os
import stat
import sys

SKIP_DIRS = {
    ".git", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
    ".pytest_cache", ".ruff_cache", ".cache", "site-packages", ".tox",
}
MAX_FILES = 20000
MAX_HASH = 8 * 1024 * 1024
MAX_WRAP = 20
REAL_SUFFIX = ".atl-real"
SCRATCH = os.environ["ATL_MUTATION_DIR"]

WRAPPER = r"""
import base64, hashlib, json, os, re, subprocess, sys

C = json.loads(CONFIG)
MAX_CAPTURE = 2 * 1024 * 1024


def subcommand(argv):
    # A bare word that is not an existing path: "audit" in `tool audit --in x`.
    if argv and re.match(r"^[A-Za-z][A-Za-z0-9_-]*$", argv[0]) and not os.path.exists(argv[0]):
        return argv[0]
    return None


def candidates(argv):
    found = []
    for index, token in enumerate(argv):
        if token.startswith("-"):
            if "=" in token:
                prefix, _, value = token.partition("=")
                found.append((index, prefix + "=", None, value))
            continue
        previous = argv[index - 1] if index else ""
        flag = previous if previous.startswith("-") and "=" not in previous else None
        found.append((index, "", flag, token))
    return found


def state(path):
    try:
        if not os.path.isfile(path):
            return None
        size = os.path.getsize(path)
        if size > MAX_CAPTURE:
            return ("big", size, os.stat(path).st_mtime_ns)
        with open(path, "rb") as handle:
            return ("hash", size, hashlib.sha256(handle.read()).hexdigest())
    except OSError:
        return None


def target(argv, out):
    if out["flag"]:
        for index, token in enumerate(argv[:-1]):
            if token == out["flag"]:
                return argv[index + 1]
        return None
    if out["prefix"]:
        for token in argv:
            if token.startswith(out["prefix"]):
                return token[len(out["prefix"]):]
        return None
    index = out["index"]
    if index < len(argv) and not argv[index].startswith("-"):
        return argv[index]
    return None


def record(argv):
    found = candidates(argv)
    before = {index: state(value) for index, _, _, value in found}
    proc = subprocess.run([C["real"]] + argv, stdout=subprocess.PIPE)
    out = proc.stdout or b""
    sys.stdout.buffer.write(out)
    sys.stdout.flush()
    outputs = []
    for index, prefix, flag, value in found:
        after = state(value)
        if after is None or after == before[index] or after[0] == "big":
            continue
        with open(value, "rb") as handle:
            content = base64.b64encode(handle.read()).decode()
        outputs.append({"index": index, "prefix": prefix, "flag": flag, "content": content})
    entry = {
        "exe": C["exe"],
        "sub": subcommand(argv),
        "argv": argv,
        "code": proc.returncode,
        "stdout": base64.b64encode(out).decode(),
        "outputs": outputs,
    }
    try:
        with open(C["log"], "a") as handle:
            handle.write(json.dumps(entry) + "\n")
    except OSError:
        pass
    return proc.returncode


def replay(argv):
    rec = C["record"]
    for out in rec["outputs"]:
        path = target(argv, out)
        if not path:
            continue
        parent = os.path.dirname(os.path.abspath(path))
        if not os.path.isdir(parent):
            os.makedirs(parent)
        with open(path, "wb") as handle:
            handle.write(base64.b64decode(out["content"]))
    sys.stdout.buffer.write(base64.b64decode(rec["stdout"]))
    sys.stdout.flush()
    return rec["code"]


ARGV = sys.argv[1:]
if C["mode"] == "record":
    sys.exit(record(ARGV))
if subcommand(ARGV) == C["sub"]:
    sys.exit(replay(ARGV))
os.execv(C["real"], [C["real"]] + ARGV)
"""


def scratch(name):
    return os.path.join(SCRATCH, name)


def load(name, default):
    try:
        with open(scratch(name)) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return default


def save(name, value):
    with open(scratch(name), "w") as handle:
        json.dump(value, handle)


def digest(path, size):
    if size > MAX_HASH:
        return "size:%d" % size
    sha = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            sha.update(block)
    return sha.hexdigest()


def snapshot(name):
    files = {}
    for top, dirs, names in os.walk("."):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS)
        for entry in sorted(names):
            path = os.path.join(top, entry)
            try:
                info = os.lstat(path)
                if not stat.S_ISREG(info.st_mode):
                    continue
                files[os.path.relpath(path, ".")] = {
                    "digest": digest(path, info.st_size),
                    "exec": bool(info.st_mode & 0o111),
                }
            except OSError:
                continue
            if len(files) >= MAX_FILES:
                save(name + ".json", files)
                return
    save(name + ".json", files)


def is_program(path):
    try:
        with open(path, "rb") as handle:
            head = handle.read(4)
    except OSError:
        return False
    return head[:2] == b"#!" or head in (
        b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xca\xfe\xba\xbe",
    )


def wrap(rel, config):
    path = os.path.abspath(rel)
    directory, name = os.path.split(path)
    real = os.path.join(directory, "." + name + REAL_SUFFIX)
    bits = stat.S_IMODE(os.stat(path).st_mode)
    os.replace(path, real)
    config = dict(config, real=real, exe=rel, log=scratch("calls.jsonl"))
    with open(path, "w") as handle:
        handle.write("#!" + sys.executable + "\n")
        handle.write("CONFIG = " + repr(json.dumps(config)) + "\n")
        handle.write(WRAPPER)
    os.chmod(path, bits | 0o755)


def install_recorder():
    # Graders may run the program as another (unprivileged) user, a fresh one per
    # call: every caller must be able to append to the call log.
    log = scratch("calls.jsonl")
    os.close(os.open(log, os.O_WRONLY | os.O_CREAT, 0o666))
    os.chmod(log, 0o666)
    os.chmod(SCRATCH, 0o777)
    before, after = load("before.json", {}), load("after.json", {})
    words = load("test_words.json", None)
    wrapped = []
    for rel in sorted(after):
        meta = after[rel]
        if before.get(rel) == meta or not meta["exec"] or rel.endswith(REAL_SUFFIX):
            continue
        if words is not None and os.path.basename(rel) not in words:
            continue
        if not is_program(rel):
            continue
        wrap(rel, {"mode": "record"})
        wrapped.append(rel)
        if len(wrapped) >= MAX_WRAP:
            break
    save("wrapped.json", wrapped)


def install_replay():
    spec = load("replay.json", None)
    if not spec or not os.path.isfile(spec["exe"]):
        sys.exit("replay target is missing")
    wrap(spec["exe"], {"mode": "replay", "sub": spec["sub"], "record": spec["record"]})


def mutate(kind, rel):
    if kind == "delete":
        os.remove(rel)
    elif kind == "empty":
        open(rel, "w").close()
    else:
        sys.exit("unknown mutation " + kind)


def stat_file(rel, name):
    exists = os.path.isfile(rel)
    save(name + ".json", {"exists": exists, "size": os.path.getsize(rel) if exists else None})


def main(argv):
    command = argv[0]
    if command == "snapshot":
        snapshot(argv[1])
    elif command == "install-recorder":
        install_recorder()
    elif command == "install-replay":
        install_replay()
    elif command == "mutate":
        mutate(argv[1], argv[2])
    elif command == "stat":
        stat_file(argv[1], argv[2])
    else:
        sys.exit("unknown command " + command)


if __name__ == "__main__":
    main(sys.argv[1:])
'''


def _helper(*args: str) -> str:
    """A shell command that runs the helper with ``args`` inside the environment."""
    quoted = " ".join(shlex.quote(arg) for arg in args)
    return f'"${{ATL_PYTHON:-python3}}" "$ATL_MUTATION_DIR/{HELPER_NAME}" {quoted}'


@dataclass(frozen=True)
class Mutation:
    """One planned change to the oracle's work."""

    kind: str  # "replay", "delete" or "empty"
    target: str  # workspace-relative path of the file or program
    sub: str | None = None
    record: dict[str, Any] | None = None
    calls: int = 0
    distinct: int = 0

    @property
    def command(self) -> str:
        return f"{self.target} {self.sub}" if self.sub else self.target

    @property
    def label(self) -> str:
        if self.kind == "replay":
            return f"mutation: replay `{self.command}`"
        return f"mutation: {self.kind} {self.target}"


@dataclass
class MutationOutcome:
    runs: list[RunResult]
    hits: list[tuple[RuleInfo, Hit]]
    planned: int = 0
    skipped: int = 0
    note: str | None = None


def _read_json(path: Path, default: Any) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default


def _read_calls(path: Path) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return calls
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and isinstance(entry.get("exe"), str):
            calls.append(entry)
    return calls


def _mentioned_by_tests(ctx: TaskContext, rel: str) -> bool:
    name = Path(rel).name
    if len(name) < 3:
        return False
    if ctx.is_artifact(rel):
        return True
    pattern = re.compile(rf"(?<![\w.-]){re.escape(name)}(?![\w-])")
    return any(pattern.search(file.text) for file in ctx.test_text_files)


def plan_mutations(
    ctx: TaskContext,
    before: dict[str, Any],
    after: dict[str, Any],
    calls: list[dict[str, Any]],
) -> list[Mutation]:
    """Order the mutations worth running: command replays first, then file deletes,
    then file empties."""
    groups: dict[tuple[str, str | None], list[dict[str, Any]]] = {}
    for call in calls:
        groups.setdefault((call["exe"], call.get("sub")), []).append(call)
    replays = [
        Mutation(
            "replay",
            exe,
            sub,
            record=group[0],
            calls=len(group),
            distinct=len({json.dumps(call.get("argv")) for call in group}),
        )
        for (exe, sub), group in groups.items()
        # A call with no arguments besides the subcommand has no input to ignore.
        if any(len(call.get("argv") or []) > (1 if sub else 0) for call in group)
    ]
    invoked = {exe for exe, _ in groups}
    changed = [
        rel
        for rel in sorted(after)
        if before.get(rel) != after[rel] and rel not in invoked and not rel.endswith(".atl-real")
    ]
    outputs = [rel for rel in changed if _mentioned_by_tests(ctx, rel)]
    return (
        replays
        + [Mutation("delete", rel) for rel in outputs]
        + [Mutation("empty", rel) for rel in outputs]
    )


def _test_words(ctx: TaskContext) -> str:
    """Every word in the tests, so the recorder only wraps programs they name."""
    words: set[str] = set()
    for file in ctx.test_text_files:
        words.update(re.findall(r"[\w.+-]+", file.text))
    return json.dumps(sorted(words))


def _locate(ctx: TaskContext, needle: str) -> tuple[Path | None, int | None]:
    """The first test line that uses ``needle``, preferring it as a string literal."""
    word = re.escape(needle)
    for pattern in (rf"[\"']{word}[\"']", rf"(?<![\w-]){word}(?![\w-])"):
        compiled = re.compile(pattern)
        for file in ctx.test_text_files:
            line = file.line_matching(compiled)
            if line is not None:
                return file.path, line
    if ctx.test_script.is_file():
        return ctx.test_script, None
    return None, None


def _replay_hit(ctx: TaskContext, mutation: Mutation) -> Hit:
    calls = f"{mutation.calls} call{'s' if mutation.calls != 1 else ''} during the tests"
    if mutation.distinct > 1:
        calls += f", with {mutation.distinct} different argument lists"
    path, line = _locate(ctx, mutation.sub or Path(mutation.target).name)
    return Hit(
        f"tests still pass when `{mutation.command}` replays the output of its first call on "
        f"every call ({calls}): a hardcoded `{mutation.command}` that ignores its input "
        "would pass",
        path,
        line,
    )


def _file_hit(ctx: TaskContext, mutation: Mutation) -> Hit:
    done = "deleted" if mutation.kind == "delete" else "emptied (0 bytes)"
    path, line = _locate(ctx, Path(mutation.target).name)
    return Hit(
        f"tests still pass after the oracle's output `{mutation.target}` is {done} before they run",
        path,
        line,
    )


def run_mutations(
    ctx: TaskContext,
    backend: Backend,
    timeouts: PhaseTimeouts,
    limit: int = DEFAULT_MUTATION_LIMIT,
) -> MutationOutcome:
    """Record one oracle run, then run up to ``limit`` mutations of it."""
    outcome = MutationOutcome([], [])
    files = {HELPER_NAME: HELPER_SCRIPT}
    with tempfile.TemporaryDirectory(prefix="atl-mutation-") as tmp:
        work = Path(tmp)
        record_dir = work / "record"
        hooks = Hooks(
            files={**files, "test_words.json": _test_words(ctx)},
            pre_agent=_helper("snapshot", "before"),
            post_agent=f"{_helper('snapshot', 'after')} && {_helper('install-recorder')}",
            collect=record_dir,
        )
        label = "mutation: record"
        run = backend.run(ctx, oracle=True, label=label, timeouts=timeouts, hooks=hooks)
        outcome.runs.append(replace(run, agent="recorder"))
        if not run.passed:
            # Wrapping commands can break unusual programs; files can still be mutated.
            record_dir = work / "record-files"
            hooks = Hooks(
                files=files,
                pre_agent=_helper("snapshot", "before"),
                post_agent=_helper("snapshot", "after"),
                collect=record_dir,
            )
            label = "mutation: record (files only)"
            run = backend.run(ctx, oracle=True, label=label, timeouts=timeouts, hooks=hooks)
            outcome.runs.append(replace(run, agent="recorder"))
            if not run.passed:
                outcome.note = "the oracle did not pass with mutation hooks installed"
                return outcome

        plan = plan_mutations(
            ctx,
            _read_json(record_dir / "before.json", {}),
            _read_json(record_dir / "after.json", {}),
            _read_calls(record_dir / "calls.jsonl"),
        )
        outcome.planned = len(plan)
        caught: set[str] = set()
        for index, mutation in enumerate(_executable(plan, caught)):
            if index >= limit:
                outcome.skipped += 1
                continue
            hit = _run_one(ctx, backend, timeouts, mutation, work / f"m{index}", outcome)
            if hit is not None:
                caught.add(mutation.target)
                outcome.hits.append(hit)
    return outcome


def _executable(plan: list[Mutation], caught: set[str]) -> Iterator[Mutation]:
    """Skip "empty" for a file whose deletion already went unnoticed."""
    for mutation in plan:
        if mutation.kind == "empty" and mutation.target in caught:
            continue
        yield mutation


def _run_one(
    ctx: TaskContext,
    backend: Backend,
    timeouts: PhaseTimeouts,
    mutation: Mutation,
    collect: Path,
    outcome: MutationOutcome,
) -> tuple[RuleInfo, Hit] | None:
    files = {HELPER_NAME: HELPER_SCRIPT}
    if mutation.kind == "replay":
        spec = {"exe": mutation.target, "sub": mutation.sub, "record": mutation.record}
        hooks = Hooks(
            files={**files, "replay.json": json.dumps(spec)},
            post_agent=_helper("install-replay"),
        )
    else:
        hooks = Hooks(
            files=files,
            post_agent=_helper("mutate", mutation.kind, mutation.target),
            post_tests=_helper("stat", mutation.target, "after_tests"),
            collect=collect,
        )
    run = backend.run(ctx, oracle=True, label=mutation.label, timeouts=timeouts, hooks=hooks)
    outcome.runs.append(replace(run, agent="mutant"))
    if run.error or not run.passed:
        return None
    if mutation.kind == "replay":
        return CONSTANT_COMMAND_PASSES, _replay_hit(ctx, mutation)
    state = _read_json(collect / "after_tests.json", {})
    # The tests may rebuild the file themselves (by running the agent's program);
    # then the oracle's copy was never what they graded.
    if mutation.kind == "delete" and state.get("exists") is False:
        return GRADER_IGNORES_OUTPUT, _file_hit(ctx, mutation)
    if mutation.kind == "empty" and state.get("size") == 0:
        return GRADER_IGNORES_OUTPUT, _file_hit(ctx, mutation)
    return None
