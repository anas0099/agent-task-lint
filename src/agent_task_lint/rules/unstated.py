"""ATL4xx: values the grader checks that the instruction never states.

Each rule reports *candidates*. A literal counts as stated when it appears in
instruction.md or, with ``search-environment = true`` (the default), in any text
file the agent can read in environment/. Opaque answers such as hashes are left
to the leakage rules, because those should never be stated.

Grader internals are not requirements: paths the harness owns (``/logs/...``,
``reward.json``, ``ctrf.json``), keys and strings in code that reports to those
files, keys the tests write into their own dicts, and modules the verifier
installs for itself. With a separate verifier (Harbor ``environment_mode =
"separate"``), paths outside the declared ``artifacts`` exist only in the
grader's container, so they are not output paths the agent must produce.
"""

from __future__ import annotations

import posixpath
from collections.abc import Iterator

from agent_task_lint.analysis.literals import Literal, is_harness_path
from agent_task_lint.model import Family, Hit, Severity
from agent_task_lint.registry import rule
from agent_task_lint.rules.leakage import short
from agent_task_lint.task import TaskContext

_SYSTEM_PREFIXES = (
    "/dev/",
    "/proc/",
    "/sys/",
    "/usr/",
    "/bin/",
    "/sbin/",
    "/etc/",
    "/lib",
    "/opt/conda",
    "/var/lib/",
    "/var/run/",
    "/run/",
)
_SCRATCH_PREFIXES = ("/tmp/", "/var/tmp/")


def _where(ctx: TaskContext) -> str:
    return ctx.layout.instruction


def _hit(literal: Literal, message: str) -> Hit:
    return Hit(message, literal.path, literal.line, literal.column)


@rule(
    "ATL401",
    "unstated-string",
    Severity.WARNING,
    Family.UNSTATED,
    summary="A string the tests compare against, or a dictionary/JSON key they read, never "
    "appears in the instruction or the agent's files.",
    rationale="If the grader wants the key `total_words` or the text `OK: 3 files`, an agent "
    "that writes `word_count` or `3 files OK` fails for reasons it could not know.",
    hint="State the exact key or text in instruction.md, or relax the test to accept "
    "reasonable variants.",
)
def unstated_string(ctx: TaskContext) -> Iterator[Hit]:
    corpus = ctx.corpus

    def stated(value: str) -> bool:
        return corpus.contains_token(value) if len(value) <= 3 else corpus.contains_text(value)

    groups: dict[str, list[Literal]] = {}
    for literal in ctx.literals.strings:
        if literal.group is not None:
            groups.setdefault(literal.group, []).append(literal)
            continue
        value = str(literal.value)
        if stated(value):
            continue
        what = "key" if literal.context == "key" else "string"
        yield _hit(
            literal,
            f"tests check the {what} {short(value, 48)!r}, which {_where(ctx)} never mentions",
        )
    # Accepted alternatives (``x in {"a", "b", "c"}``): stating any one of them
    # tells the agent what kind of value is wanted, so report a set only when
    # none of its members appears.
    for members in groups.values():
        if any(stated(str(m.value)) for m in members):
            continue
        members.sort(key=lambda m: (m.line, m.column))
        first = members[0]
        if len(members) == 1:
            value = short(str(first.value), 48)
            yield _hit(
                first, f"tests check the string {value!r}, which {_where(ctx)} never mentions"
            )
            continue
        shown = ", ".join(repr(short(str(m.value), 20)) for m in members[:3])
        more = f" and {len(members) - 3} more" if len(members) > 3 else ""
        yield _hit(first, f"tests accept one of {shown}{more}, which {_where(ctx)} never mentions")


def _path_stated(ctx: TaskContext, value: str) -> bool:
    if value.startswith(_SYSTEM_PREFIXES) or value.startswith(_SCRATCH_PREFIXES):
        return True
    if is_harness_path(value):
        return True  # the harness's own logs and result files
    if ctx.artifacts_scope_writes and not ctx.is_agent_writable(value):
        return True  # lives only in the separate verifier container
    stripped = value.rstrip("/")
    roots = {ctx.settings.agent_workdir.rstrip("/"), *ctx.settings.agent_writable_paths}
    if stripped in roots or stripped.startswith(("/tests", "/solution", "/oracle")):
        return True
    base = posixpath.basename(stripped)
    rel = ctx.workspace_rel(stripped)
    if rel is not None and not value.startswith("/") and base in ctx.test_basenames:
        return True  # relative path to grader data next to the tests
    if rel is not None and (rel in ctx.environment_rel_paths or base in ctx.environment_basenames):
        return True
    corpus = ctx.corpus
    candidates = {stripped, base} | ({rel} if rel else set())
    return any(c and corpus.contains_token(c) for c in candidates)


@rule(
    "ATL402",
    "unstated-path",
    Severity.WARNING,
    Family.UNSTATED,
    summary="A file path the tests read, write or check is never mentioned in the "
    "instruction and does not exist in the environment.",
    rationale="Graders that look for /app/output/result.json fail every agent that wrote "
    "/app/result.json as instructed.",
    hint="Name the exact output path in instruction.md.",
)
def unstated_path(ctx: TaskContext) -> Iterator[Hit]:
    for literal in ctx.literals.paths:
        value = str(literal.value)
        if not _path_stated(ctx, value):
            yield _hit(literal, f"tests use the path {value!r}, which {_where(ctx)} never mentions")


@rule(
    "ATL403",
    "unstated-interface",
    Severity.WARNING,
    Family.UNSTATED,
    summary="A module, function, class or CLI flag the tests call on the agent's code is "
    "never named in the instruction or the agent's files.",
    rationale="An agent cannot guess that the grader imports `count_words` from "
    "`wordcount` or passes `--json`.",
    hint="Name the module, function signature and flags in instruction.md, or ship a stub "
    "in environment/ that defines them.",
)
def unstated_interface(ctx: TaskContext) -> Iterator[Hit]:
    corpus = ctx.corpus
    for literal in ctx.literals.modules:
        name = str(literal.value)
        if not (corpus.contains_token(name) or corpus.contains_token(f"{name}.py")):
            yield _hit(
                literal, f"tests import the module `{name}`, which {_where(ctx)} never names"
            )
    for literal in ctx.literals.names:
        name = str(literal.value)
        if not corpus.contains_token(name):
            yield _hit(
                literal,
                f"tests use `{name}` ({literal.context}), which {_where(ctx)} never names",
            )
    for literal in ctx.literals.flags:
        flag = str(literal.value)
        if not corpus.contains_token(flag):
            yield _hit(
                literal,
                f"tests pass the flag {flag!r} to the agent's program, which {_where(ctx)} "
                "never mentions",
            )


@rule(
    "ATL404",
    "unstated-format",
    Severity.WARNING,
    Family.UNSTATED,
    summary="A regex or strftime/strptime format the tests enforce has no matching example "
    "or description in the instruction.",
    rationale="Format checks are where correct-but-different answers die: `2026-01-31` versus "
    "`01/31/2026`, `3.50` versus `3.5`.",
    hint="Show an example of the exact format in instruction.md (a matching example counts).",
)
def unstated_format(ctx: TaskContext) -> Iterator[Hit]:
    corpus = ctx.corpus
    for literal in ctx.literals.formats:
        pattern = str(literal.value)
        if literal.context == "strftime":
            stated = corpus.has_strftime_example(pattern)
        else:
            stated = corpus.has_regex_example(pattern)
        if not stated:
            yield _hit(
                literal,
                f"tests enforce the {literal.context} format `{short(pattern, 48)}`, but "
                f"{_where(ctx)} shows no example of it",
            )


@rule(
    "ATL405",
    "unstated-numeric-limit",
    Severity.INFO,
    Family.UNSTATED,
    summary="A tolerance, rounding precision, exit code, HTTP status or time limit the tests "
    "enforce is not stated in the instruction.",
    rationale="Hidden precision and performance limits turn correct solutions into failures "
    "and make results depend on the hardware the grader runs on.",
    hint="State the precision, the expected exit code or the time budget in instruction.md.",
)
def unstated_numeric_limit(ctx: TaskContext) -> Iterator[Hit]:
    corpus = ctx.corpus
    for literal in ctx.literals.numbers:
        value = literal.value
        if isinstance(value, str) or corpus.contains_number(value, literal.context):
            continue
        yield _hit(
            literal,
            f"tests enforce {_describe_limit(literal.context, value)}, which "
            f"{_where(ctx)} never states",
        )


def _describe_limit(context: str, value: float) -> str:
    if context == "rounding":
        return f"rounding to {value:g} decimal places"
    if context == "exit code":
        return f"exit code {value:g}"
    if context == "status code":
        return f"HTTP status {value:g}"
    if context == "time limit":
        return f"a time limit of {value:g}s"
    return f"a {context} of {value:g}"
