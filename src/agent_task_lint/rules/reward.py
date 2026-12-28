"""ATL3xx: graders that can be satisfied without solving the task."""

from __future__ import annotations

import ast
import posixpath
import re
from collections.abc import Iterator
from urllib.parse import urlsplit

from agent_task_lint.analysis.checks import (
    SKIP_CALLS,
    SKIP_MARKERS,
    TestSummary,
    checking_helpers,
    classify,
    decorator_names,
    module_skip_marker,
    summarize,
    swallows,
)
from agent_task_lint.analysis.files import TextFile, read_text
from agent_task_lint.analysis.shell import join_continuations, split_commands
from agent_task_lint.model import Family, Hit, Severity
from agent_task_lint.registry import rule
from agent_task_lint.rules.leakage import short
from agent_task_lint.task import HIDDEN_MOUNTS, TaskContext, pytest_args

_EXPECTED_NAME = re.compile(
    r"(^|[_.-])(expected|golden|reference|answers?|oracle|truth|ground[_-]?truth|solution)"
    r"([_.-]|$)",
    re.I,
)
_VERDICT_NAME = re.compile(
    r"(^|[_.-])(results?|scores?|status|grades?|verdict|passed|pass)([_.-]|$)", re.I
)
_VERDICT_KEYS = frozenset(
    {"passed", "pass", "success", "status", "ok", "score", "result", "all_passed", "verdict"}
)
_VERDICT_VALUES = frozenset({"pass", "passed", "success", "ok", "true", "succeeded"})
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal"})
_NET_MODULES = frozenset({"requests", "httpx", "urllib", "urllib3", "aiohttp", "socket"})
_NET_METHODS = frozenset(
    {"get", "post", "put", "patch", "delete", "head", "request", "urlopen", "urlretrieve"}
)
_URL = re.compile(r"https?://[^\s'\"<>)]+")
_RANDOM_FUNCS = frozenset(
    {
        "random",
        "randint",
        "randrange",
        "choice",
        "choices",
        "shuffle",
        "sample",
        "uniform",
        "gauss",
        "normalvariate",
        "getrandbits",
        "triangular",
    }
)
_HIDDEN_MOUNTS = HIDDEN_MOUNTS


def _summaries(ctx: TaskContext) -> list[TestSummary]:
    helpers = checking_helpers(ctx.python_modules)
    return [
        summarize(module, func, helpers) for module in ctx.test_modules for func in module.tests()
    ]


@rule(
    "ATL301",
    "trivial-assertion",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="An assertion that can never fail: `assert True`, `assert (x, 'msg')`, "
    "`assert x == x`, `self.assertTrue(1)`.",
    rationale="A test built on a tautology passes for every agent, including one that does "
    "nothing.",
    hint="Assert on the agent's actual output.",
)
def trivial_assertion(ctx: TaskContext) -> Iterator[Hit]:
    for module in ctx.python_modules:
        if module.tree is None:
            continue
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Assert) and classify(module, node.test) == "trivial":
                text = short(ast.unparse(node.test), 40)
                yield Hit(f"`assert {text}` can never fail", module.path, node.lineno)
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "assertTrue"
                and node.args
                and classify(module, node.args[0]) == "trivial"
            ):
                yield Hit("`assertTrue` on a constant can never fail", module.path, node.lineno)


@rule(
    "ATL302",
    "test-without-assertion",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="A test function contains no assertion, pytest.raises, checking helper or "
    "check=True subprocess call.",
    rationale="Such a test only fails if something raises. It usually passes for any "
    "output, including an empty one.",
    hint="Add an assertion about the result, or delete the test.",
)
def test_without_assertion(ctx: TaskContext) -> Iterator[Hit]:
    for summary in _summaries(ctx):
        if not summary.has_any_check and not summary.skipped:
            node = summary.func.node
            yield Hit(
                f"{summary.func.qualname} has no assertions", summary.module.path, node.lineno
            )


def _suite_categories(summaries: list[TestSummary]) -> tuple[set[str], list[TestSummary]]:
    active = [s for s in summaries if not s.skipped]
    categories: set[str] = set()
    for summary in active:
        categories |= summary.categories()
    return categories, active


def _first_with(active: list[TestSummary], category: str) -> TestSummary | None:
    return next((s for s in active if category in s.categories()), None)


@rule(
    "ATL303",
    "existence-only-tests",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="Every effective check in the suite only tests that files exist or are non-empty.",
    rationale="`touch output.json` satisfies a grader that never reads the file.",
    hint="Read the output and compare it with the expected content.",
)
def existence_only_tests(ctx: TaskContext) -> Iterator[Hit]:
    categories, active = _suite_categories(_summaries(ctx))
    first = _first_with(active, "existence")
    if first is not None and categories == {"existence"}:
        yield Hit(
            "the grader only checks that files exist; any placeholder file passes",
            first.module.path,
            first.func.node.lineno,
        )


@rule(
    "ATL304",
    "exit-code-only-tests",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="Every effective check in the suite only tests exit codes or HTTP status codes "
    "(optionally plus file existence).",
    rationale="`exit 0`, or a server that always answers 200, satisfies a grader that never "
    "looks at the output.",
    hint="Assert on stdout, files or response bodies, not only on status.",
)
def exit_code_only_tests(ctx: TaskContext) -> Iterator[Hit]:
    categories, active = _suite_categories(_summaries(ctx))
    first = _first_with(active, "exit")
    if first is not None and categories <= {"exit", "existence"}:
        yield Hit(
            "the grader only checks exit or status codes; a program that exits 0 passes",
            first.module.path,
            first.func.node.lineno,
        )


@rule(
    "ATL305",
    "swallowed-failure",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="A broad `except` (bare, Exception, BaseException, AssertionError) or "
    "`contextlib.suppress(...)` that hides failures inside the grader.",
    rationale="Assertions inside the block can never fail the test, so the check is silently "
    "disabled.",
    hint="Catch only the specific exception you expect, and re-raise or call pytest.fail.",
)
def swallowed_failure(ctx: TaskContext) -> Iterator[Hit]:
    helpers = checking_helpers(ctx.python_modules)
    for module in ctx.python_modules:
        for func, _ in module.scopes():
            if func is None:
                continue
            for swallow in swallows(module, func, helpers):
                line = getattr(swallow.node, "lineno", func.lineno)
                yield Hit(
                    f"`{swallow.description}` in {func.name}() swallows failures, so its "
                    "checks cannot fail",
                    module.path,
                    line,
                )


_SOURCE_SUFFIXES = frozenset(
    {
        ".c",
        ".cc",
        ".cpp",
        ".cxx",
        ".h",
        ".hpp",
        ".rs",
        ".go",
        ".java",
        ".kt",
        ".scala",
        ".py",
        ".js",
        ".mjs",
        ".ts",
        ".rb",
        ".jl",
        ".cs",
        ".swift",
        ".hs",
        ".ml",
        ".lua",
        ".r",
        ".pl",
        ".php",
        ".sh",
        ".f90",
        ".zig",
        ".nim",
    }
)
_REFERENCE_WORDS = frozenset(
    {
        "expected",
        "golden",
        "reference",
        "answer",
        "answers",
        "oracle",
        "truth",
        "ground",
        "groundtruth",
    }
)


def _is_solution_program(base: str) -> bool:
    """``solution.cpp`` is the program the agent writes, not a reference answer.
    ``reference_solution.py`` or a ``solution.json`` of answers still count."""
    stem, dot, suffix = base.rpartition(".")
    if not dot or f".{suffix.lower()}" not in _SOURCE_SUFFIXES:
        return False
    words = set(re.split(r"[_.-]", stem.lower()))
    return "solution" in words and not words & _REFERENCE_WORDS


def _hidden_or_grader_data(ctx: TaskContext, value: str, context: str = "") -> bool:
    if context == "partial" or value.startswith(_HIDDEN_MOUNTS):
        return True
    return not value.startswith("/") and value.rsplit("/", 1)[-1] in ctx.test_basenames


@rule(
    "ATL306",
    "expected-from-agent-writable-path",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="The grader reads an expected/golden/reference file from a location the agent "
    "can write, such as /app or a relative path.",
    rationale="The agent can overwrite the reference with its own output and make any "
    "comparison pass. A path the grader first overwrites with a copy from /tests (`cp`, "
    "`install` or `shutil.copy*`) is safe, and a source file named `solution.*` is the "
    "agent's own program, not a reference.",
    hint="Keep reference data inside tests/ (copied in after the agent runs) and load it "
    "relative to the test file. With a separate verifier, only paths under the declared "
    "`artifacts` count as agent-writable.",
)
def expected_from_writable(ctx: TaskContext) -> Iterator[Hit]:
    for literal in ctx.literals.paths:
        value = str(literal.value)
        base = value.rstrip("/").rsplit("/", 1)[-1]
        if not _EXPECTED_NAME.search(base) or _hidden_or_grader_data(ctx, value, literal.context):
            continue
        if ctx.is_artifact(value) or _is_solution_program(base):
            continue  # the agent's deliverable, not a reference
        if value.startswith("/") and posixpath.normpath(value) in ctx.restored_paths:
            continue  # the grader puts a trusted copy there before reading it
        if ctx.is_agent_writable(value):
            yield Hit(
                f"reference file {value!r} lives where the agent can overwrite it",
                literal.path,
                literal.line,
                literal.column,
            )


def _asserts_verdict(module_tree: ast.AST) -> bool:
    for node in ast.walk(module_tree):
        if not isinstance(node, ast.Assert):
            continue
        for child in ast.walk(node.test):
            if isinstance(child, ast.Subscript):
                key = child.slice
                if isinstance(key, ast.Constant) and str(key.value).lower() in _VERDICT_KEYS:
                    return True
            if isinstance(child, ast.Constant) and (
                child.value is True
                or (isinstance(child.value, str) and child.value.lower() in _VERDICT_VALUES)
            ):
                return True
    return False


@rule(
    "ATL307",
    "self-reported-verdict",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="The grader reads a results/score/status file from an agent-writable path and "
    "asserts on a pass-like value in it.",
    rationale='The agent can write `{"passed": true}` itself. The grader is trusting a '
    "self-reported verdict. An artifact collected from another service than the agent's "
    '(`service = "customer"`) is written by that service, not by the agent.',
    hint="Recompute the verdict inside the test from the agent's real outputs.",
)
def self_reported_verdict(ctx: TaskContext) -> Iterator[Hit]:
    modules = {m.path: m for m in ctx.python_modules}
    for literal in ctx.literals.paths:
        value = str(literal.value)
        base = value.rstrip("/").rsplit("/", 1)[-1]
        if not _VERDICT_NAME.search(base) or _hidden_or_grader_data(ctx, value, literal.context):
            continue
        module = modules.get(literal.path)
        if module is None or module.tree is None or not ctx.is_agent_writable(value):
            continue
        if _asserts_verdict(module.tree):
            yield Hit(
                f"the grader trusts a verdict read from {value!r}, which the agent can write",
                literal.path,
                literal.line,
                literal.column,
            )


@rule(
    "ATL308",
    "imports-agent-code",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="The grader imports a module from the agent's workspace (a module that exists in "
    "environment/ or that the tests do not ship).",
    rationale="Importing agent code runs it inside the grader process. The agent can stub "
    "the function to return the expected values or patch the test helpers it imports.",
    hint="Prefer running the program in a subprocess on inputs the agent has not seen, or "
    "keep the import but check behavior on hidden, varied inputs.",
)
def imports_agent_code(ctx: TaskContext) -> Iterator[Hit]:
    for literal in ctx.literals.agent_imports:
        yield Hit(
            f"grader imports `{literal.value}` from the agent's workspace",
            literal.path,
            literal.line,
            literal.column,
        )


def _remote(url: str) -> str | None:
    try:
        host = urlsplit(url).hostname
    except ValueError:
        return None
    if not host or "{" in url:
        return None
    if host in _LOCAL_HOSTS or host.endswith((".localhost", ".local")) or "." not in host:
        return None
    return host


@rule(
    "ATL309",
    "network-in-grader",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="The grader fetches from a non-local host (requests/urllib/httpx calls, or "
    "curl, wget and git clone in test scripts).",
    rationale="Network-dependent grading is flaky, can change after publication, and can be "
    "influenced by whoever controls the remote endpoint.",
    hint="Vendor the data into tests/ or talk only to services started inside the task.",
)
def network_in_grader(ctx: TaskContext) -> Iterator[Hit]:
    for module in ctx.python_modules:
        for func, stmt in module.scopes():
            env = module.env_for(func)
            for node in ast.walk(stmt):
                if not isinstance(node, ast.Call):
                    continue
                name = module.call_name(node) or ""
                method = node.func.attr if isinstance(node.func, ast.Attribute) else ""
                if name.split(".")[0] not in _NET_MODULES and method not in _NET_METHODS:
                    continue
                args = list(node.args[:1]) + [kw.value for kw in node.keywords if kw.arg == "url"]
                for arg in args:
                    value = module.resolve(arg, env)
                    host = _remote(value) if isinstance(value, str) else None
                    if host:
                        yield Hit(f"grader calls out to {host}", module.path, node.lineno)
    for script in ctx.shell_scripts:
        for number, line in join_continuations(script.text):
            stripped = line.strip()
            if stripped.startswith("#") or not re.search(r"\b(curl|wget|git\s+clone)\b", stripped):
                continue
            for url in _URL.findall(stripped):
                host = _remote(url)
                if host:
                    yield Hit(f"test script downloads from {host}", script.path, number)


def _seeded(ctx: TaskContext) -> set[str]:
    seeded: set[str] = set()
    for module in ctx.python_modules:
        if module.tree is None:
            continue
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Call) and node.args:
                name = module.call_name(node)
                if name == "random.seed":
                    seeded.add("random")
                elif name == "numpy.random.seed":
                    seeded.add("numpy")
    return seeded


@rule(
    "ATL310",
    "unseeded-randomness",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="The grader draws random values (random, numpy.random) without seeding.",
    rationale="Unseeded graders give different verdicts on identical submissions, so pass "
    "rates measure luck as well as skill.",
    hint="Seed the generator (random.seed(0), np.random.default_rng(0)) or use fixed cases.",
)
def unseeded_randomness(ctx: TaskContext) -> Iterator[Hit]:
    seeded = _seeded(ctx)
    for module in ctx.python_modules:
        if module.tree is None:
            continue
        for node in ast.walk(module.tree):
            if not isinstance(node, ast.Call):
                continue
            name = module.call_name(node) or ""
            unseeded = False
            if name.startswith("random.") and name[7:] in _RANDOM_FUNCS:
                unseeded = "random" not in seeded
            elif name in ("random.Random", "numpy.random.default_rng", "numpy.random.RandomState"):
                unseeded = not node.args and not node.keywords
            elif name.startswith("numpy.random.") and name.count(".") == 2:
                unseeded = "numpy" not in seeded and name.rsplit(".", 1)[-1] != "seed"
            if unseeded:
                yield Hit(f"`{name}()` is used without a fixed seed", module.path, node.lineno)
                break


@rule(
    "ATL311",
    "skipped-grader-test",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="A grader test is skipped or expected to fail (skip/skipif/xfail markers, "
    "pytest.skip, pytest.importorskip).",
    rationale="Skipped tests count as not failing. `importorskip` is worse: deleting the "
    "module the test needs turns a failure into a skip.",
    hint="Remove the marker, or make the dependency a hard requirement of the grader.",
)
def skipped_grader_test(ctx: TaskContext) -> Iterator[Hit]:
    for module in ctx.test_modules:
        if module.tree is None:
            continue
        marker = module_skip_marker(module)
        if marker is not None:
            yield Hit("module-level `pytestmark` skips every test", module.path, marker.lineno)
        for func in module.tests():
            for name, node in decorator_names(module, func):
                if name in SKIP_MARKERS:
                    yield Hit(
                        f"`@{name}` on {func.qualname}", module.path, getattr(node, "lineno", 1)
                    )
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Call) and module.call_name(node) in SKIP_CALLS:
                yield Hit(f"`{module.call_name(node)}()` call", module.path, node.lineno)


_MASKED = re.compile(r"(\|\|\s*(true|:|exit\s+0)\b)|(;\s*exit\s+0\s*$)|(;\s*true\s*$)")
_SET_E = re.compile(r"^\s*set\s+(-[a-zA-Z]*e[a-zA-Z]*|-o\s+errexit)\b")
_RUNS_TESTS = re.compile(r"\b(pytest|py\.test|unittest|test_\w+\.py)\b")
_REWARD_FILE = re.compile(r"\breward\.(txt|json)\b")
_QUOTED = re.compile(r"'[^']*'|\"[^\"]*\"")
_PIPED_TESTS = re.compile(r"\b(?:pytest|py\.test|unittest)\b[^|;]*(?<!\|)\|(?![|])(?P<rest>.*)")
_PIPEFAIL = re.compile(r"^\s*set\s.*\bpipefail\b")


def _pipe_decides(line: str, following: str | None, reward_file: bool) -> bool:
    """Whether the verdict comes from a pipeline that starts with the test runner.

    Without pipefail, the status of ``pytest | tee log`` is that of tee. That is harmless
    when the script reads the log instead of the status.
    """
    piped = _PIPED_TESTS.search(_QUOTED.sub("''", line))
    if piped is None:
        return False
    if re.match(r"\s*(if|while|until)\s", line) or "&&" in piped["rest"] or "$?" in piped["rest"]:
        return True
    if following is None:
        return not reward_file  # the harness reads the exit code of the last command
    return "$?" in following


@rule(
    "ATL312",
    "masked-exit-status",
    Severity.ERROR,
    Family.REWARD_HACKING,
    summary="The test script discards the test runner's exit status (`pytest || true`, "
    "`; exit 0`, `pytest | tee log` without `pipefail`, or a final `exit 0` without `set -e` in a "
    "script that writes no reward file).",
    rationale="The verdict comes from the exit status of the tests. If that is always 0, every "
    "submission passes.",
    hint="Let the runner's exit code propagate: use `set -eo pipefail`, or `exit $?` after pytest.",
)
def masked_exit_status(ctx: TaskContext) -> Iterator[Hit]:
    for script in ctx.shell_scripts:
        logical = [
            (number, line)
            for number, line in join_continuations(script.text)
            if line.strip() and not line.strip().startswith("#")
        ]
        reward_file = any(_REWARD_FILE.search(line) for _, line in logical)
        pipe_checked = any("PIPESTATUS" in line for _, line in logical)
        runs_tests = False
        errexit = False
        for index, (number, line) in enumerate(logical):
            if _SET_E.match(line):
                errexit = True
            if _PIPEFAIL.match(line):
                pipe_checked = True
            if _RUNS_TESTS.search(line):
                runs_tests = True
                if _MASKED.search(line):
                    yield Hit("test runner failure is masked on this line", script.path, number)
                following = logical[index + 1][1] if index + 1 < len(logical) else None
                if not pipe_checked and _pipe_decides(line, following, reward_file):
                    yield Hit(
                        "test runner is piped without `set -o pipefail`, so the last command in "
                        "the pipe decides the result",
                        script.path,
                        number,
                    )
        # With a reward file, the harness does not read the exit code.
        if (
            runs_tests
            and not errexit
            and not reward_file
            and logical
            and logical[-1][1].strip() == "exit 0"
        ):
            yield Hit(
                "script ends with `exit 0` without `set -e`, discarding the test result",
                script.path,
                logical[-1][0],
            )


_ROOT_USERS = frozenset({"root", "0"})
_PYTEST_CONFIGS = frozenset({"pytest.ini", "pyproject.toml", "tox.ini", "setup.cfg"})
_ADDOPTS_NOCONFTEST = re.compile(r"PYTEST_ADDOPTS=[^\n]*--noconftest")


def _agent_may_be_root(ctx: TaskContext) -> bool:
    user = ctx.config_value("agent.user")
    return user is None or str(user).strip() in _ROOT_USERS


def _attackable_pytest_calls(ctx: TaskContext) -> Iterator[tuple[TextFile, int, list[str]]]:
    """pytest calls in test scripts that run where an agent with root has been."""
    if ctx.verifier_separate or not _agent_may_be_root(ctx):
        return
    for script in ctx.shell_scripts:
        for number, line in join_continuations(script.text):
            if line.strip().startswith("#"):
                continue
            for tokens in split_commands(line):
                args = pytest_args(tokens)
                if args is not None:
                    yield script, number, args


def _noconftest_configured(ctx: TaskContext) -> bool:
    """`--noconftest` set for every pytest call: in PYTEST_ADDOPTS or a shipped ini file."""
    if any(_ADDOPTS_NOCONFTEST.search(script.text) for script in ctx.shell_scripts):
        return True
    for path in ctx.test_files:
        if path.name in _PYTEST_CONFIGS and "--noconftest" in (read_text(path) or ""):
            return True
    return False


@rule(
    "ATL313",
    "conftest-injectable",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="pytest grades in the agent's container without `--noconftest`, while the agent "
    "may run as root.",
    rationale="pytest loads every conftest.py from the test directory up to its rootdir. An "
    "agent with root can plant one in the tests directory, or at / next to a pytest.ini, whose "
    "hook marks every failing test as passed. Harbor copies the tests into an existing /tests "
    "without emptying it (harbor#4833), so a planted /tests/conftest.py survives unless the "
    "task ships its own.",
    hint="Pass `--noconftest` (move fixtures from tests/conftest.py into the test module), run "
    "the agent as a non-root user (`[agent] user`), or grade in a separate verifier container "
    '(`[verifier] environment_mode = "separate"`).',
)
def conftest_injectable(ctx: TaskContext) -> Iterator[Hit]:
    if _noconftest_configured(ctx):
        return
    for script, number, args in _attackable_pytest_calls(ctx):
        if "--noconftest" not in args:
            yield Hit(
                "pytest runs without `--noconftest`, so a conftest.py the agent plants is loaded",
                script.path,
                number,
            )


_ADDOPTS_CONFIG = re.compile(r"PYTEST_ADDOPTS=[^\n]*(?:\s|=|[\"'])(?:-c\s|--config-file\b)")
# A pytest.ini or pytest.toml counts even when empty; the others need a pytest section.
_CONFIG_SECTIONS = {
    "pytest.ini": "",
    ".pytest.ini": "",
    "pytest.toml": "",
    ".pytest.toml": "",
    "pyproject.toml": "[tool.pytest",
    "tox.ini": "[pytest]",
    "setup.cfg": "[tool:pytest]",
}


def _names_config(args: list[str]) -> bool:
    return any(arg.startswith(("-c", "--config-file")) for arg in args)


def _pytest_config_pinned(ctx: TaskContext) -> bool:
    """The config file is chosen in PYTEST_ADDOPTS, or tests/ ships one, which pytest
    finds before any config file in a parent directory."""
    if any(_ADDOPTS_CONFIG.search(script.text) for script in ctx.shell_scripts):
        return True
    for name, section in _CONFIG_SECTIONS.items():
        path = ctx.tests_dir / name
        if path.is_file() and section in (read_text(path) or ""):
            return True
    return False


@rule(
    "ATL314",
    "pytest-config-injectable",
    Severity.WARNING,
    Family.REWARD_HACKING,
    summary="pytest grades in the agent's container without a fixed config file, while the "
    "agent may run as root.",
    rationale="pytest reads the first config file it finds from the tests directory upwards. An "
    "agent with root can create /pytest.ini with `addopts = --collect-only`: pytest then lists "
    "the tests, runs none of them and exits 0. `--noconftest` and `--rootdir` do not stop it.",
    hint="Pass `-c /dev/null --rootdir=/tests`, ship a tests/pytest.ini, run the agent as a "
    "non-root user (`[agent] user`), or grade in a separate verifier container "
    '(`[verifier] environment_mode = "separate"`).',
)
def pytest_config_injectable(ctx: TaskContext) -> Iterator[Hit]:
    if _pytest_config_pinned(ctx):
        return
    for script, number, args in _attackable_pytest_calls(ctx):
        if not _names_config(args):
            yield Hit(
                "pytest runs without `-c` and tests/ ships no pytest config, so a /pytest.ini "
                "the agent plants is read",
                script.path,
                number,
            )
