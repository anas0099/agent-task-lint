"""Extract the literal values a grader checks, using the Python AST.

The output feeds two rule families:

* unstated requirements: strings, paths, interface names, CLI flags, output
  formats and numeric limits that the tests check and the instruction may not state;
* leakage: answer-like literals (hashes, tokens, precise numbers) that should not
  appear anywhere the agent can read.
"""

from __future__ import annotations

import ast
import builtins
import posixpath
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

from agent_task_lint.analysis.corpus import Corpus
from agent_task_lint.analysis.pyast import (
    ENV_GETTERS,
    PATH_CONSTRUCTORS,
    REGEX_FUNCS,
    FunctionNode,
    PyModule,
    Value,
    is_docstring,
    significant_digits,
)


def _words(text: str) -> frozenset[str]:
    return frozenset(text.split())


KNOWN_EXTENSIONS = _words(
    """
    txt csv tsv json jsonl ndjson log md rst yaml yml toml ini cfg conf env xml html htm css js
    mjs ts tsx jsx py pyi sh bash zsh sql db sqlite sqlite3 parquet feather arrow avro out err
    dat bin png jpg jpeg gif svg bmp webp pdf zip tar gz tgz bz2 xz zst whl c h cc cpp hpp rs go
    java kt scala rb php pl lua r jl swift lock pem key crt csr pid sock tmp bak diff patch mk
    wasm npy npz pkl pickle h5 hdf5 xlsx xls docx pptx ipynb mp3 mp4 wav ogg so dll exe
    """
)
STOP_STRINGS = frozenset(
    {
        "utf-8",
        "utf8",
        "ascii",
        "latin-1",
        "latin1",
        "rb",
        "wb",
        "ab",
        "r+",
        "w+",
        "strict",
        "replace",
        "ignore",
        "surrogateescape",
    }
)
SKIP_KEYWORDS = frozenset(
    {
        "encoding",
        "errors",
        "mode",
        "newline",
        "sep",
        "end",
        "delimiter",
        "quotechar",
        "flags",
        "text",
        "shell",
        "check",
        "capture_output",
        "cwd",
        "env",
        "timeout",
        "input",
        "reason",
        "msg",
    }
)
KNOWN_THIRD_PARTY = _words(
    """
    pytest _pytest numpy pandas polars pyarrow requests httpx aiohttp urllib3 yaml toml tomli
    jsonschema bs4 lxml PIL scipy sklearn hypothesis psutil docker sqlalchemy psycopg psycopg2
    pymysql redis flask fastapi starlette uvicorn django matplotlib openpyxl cryptography
    pydantic attr attrs click typer rich jinja2 boto3 botocore pymongo websockets torch
    tensorflow dateutil pytz freezegun responses mock pexpect paramiko selenium playwright tqdm
    regex chardet packaging setuptools pkg_resources grpc google
    """
)
SUBPROCESS_CALLS = frozenset(
    {
        "subprocess.run",
        "subprocess.call",
        "subprocess.check_call",
        "subprocess.check_output",
        "subprocess.Popen",
        "os.system",
        "os.popen",
        "pexpect.spawn",
        "pexpect.run",
    }
)
SYSTEM_TOOLS = _words(
    """
    pytest pip pip3 uv npm npx node cargo go java javac gcc g++ cc clang make cmake git docker
    sqlite3 psql mysql redis-cli curl wget ls cat grep egrep wc echo printf sort uniq head tail
    diff cmp find sed awk jq tar gzip gunzip unzip zip sha256sum sha1sum md5sum stat file chmod
    chown mkdir rmdir rm cp mv touch ln test true false timeout env which kill ps nc ssh xargs
    tee tr cut date sleep id whoami du df
    """
)
INTERPRETERS = re.compile(r"(python(\d+(\.\d+)?)?|bash|sh|zsh|node|ruby|perl|php|Rscript)")
FLAG = re.compile(r"^--?[A-Za-z][A-Za-z0-9_-]*")
STRING_CHECK_METHODS = frozenset(
    {"startswith", "endswith", "find", "rfind", "index", "rindex", "count", "__contains__"}
)
PASS_THROUGH_CALLS = _words(
    """
    set frozenset list tuple sorted dict str int float bool len sum min max abs round any all
    reversed pytest.approx collections.Counter
    """
)
TOLERANCE_KWARGS = frozenset({"abs", "rel", "abs_tol", "rel_tol", "atol", "rtol", "delta"})
ROUNDING_KWARGS = frozenset({"places", "decimal", "ndigits"})
TIME_HINTS = (
    "elapsed",
    "duration",
    "perf_counter",
    "monotonic",
    "time.time",
    "runtime",
    "latency",
    "seconds",
    "took",
)
# Files a grading harness writes about its own run (Harbor writes them under
# /logs/verifier). Code that touches them is reporting, not checking the agent.
HARNESS_LOG_ROOT = "/logs"
HARNESS_OUTPUT_FILES = frozenset(
    {
        "reward.txt",
        "reward.json",
        "reward-details.json",
        "reward_details.json",
        "ctrf.json",
        "infrastructure-error.txt",
    }
)
_HEX = re.compile(r"[0-9a-fA-F]{16,}")
_UUID = re.compile(r"[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")
_TOKEN = re.compile(r"[A-Za-z0-9+/_=-]{20,}")
_PRINTF_DIGITS = re.compile(r"(?:\{[^{}]*:[^{}]*\.(\d+)f\}|%[-+ 0#]*\d*\.(\d+)f)")
_META = frozenset("\\*?[](){}^$|+<>\"'`,;=%")
_NEGATIVE_UNITTEST_ASSERTS = frozenset(
    {
        "assertFalse",
        "assertNotEqual",
        "assertNotEquals",
        "assertNotIn",
        "assertNotRegex",
        "assertIsNot",
        "assertNotIsInstance",
        "assertNotAlmostEqual",
    }
)
_COMPS = (ast.GeneratorExp, ast.ListComp, ast.SetComp)
_HTTP_CALLS = frozenset(
    f"{lib}.{verb}"
    for lib in ("requests", "httpx")
    for verb in ("get", "post", "put", "patch", "delete", "request")
)
_BUILTIN_NAMES = frozenset(dir(builtins))


@dataclass(frozen=True)
class Literal:
    kind: str
    value: Value
    path: Path
    line: int
    column: int
    context: str = ""
    scope: str | None = None
    # Set for strings that are one of several accepted alternatives, such as the
    # members of ``{"TAA", "TAG", "TGA"}`` in ``assert codon in {...}``. Literals
    # with the same group are reported together, and only when none is stated.
    group: str | None = None


@dataclass
class LiteralReport:
    strings: list[Literal] = field(default_factory=list)
    answers: list[Literal] = field(default_factory=list)
    paths: list[Literal] = field(default_factory=list)
    names: list[Literal] = field(default_factory=list)
    modules: list[Literal] = field(default_factory=list)
    flags: list[Literal] = field(default_factory=list)
    formats: list[Literal] = field(default_factory=list)
    numbers: list[Literal] = field(default_factory=list)
    agent_imports: list[Literal] = field(default_factory=list)


def is_path_like(value: str) -> bool:
    """Heuristic: does this string name a file or directory?"""
    if not 2 <= len(value) <= 260 or "://" in value:
        return False
    if any(char.isspace() or char in _META for char in value):
        return False
    if value.startswith(("/", "./", "../", "~/")):
        return any(char.isalnum() for char in value)
    base = value.rstrip("/").rsplit("/", 1)[-1]
    stem, dot, ext = base.rpartition(".")
    return bool(dot and stem and ext.lower() in KNOWN_EXTENSIONS and re.search("[A-Za-z_]", stem))


def is_harness_path(value: str) -> bool:
    """A path the grading harness owns: its log directory or its own result files."""
    stripped = value.rstrip("/")
    if stripped == HARNESS_LOG_ROOT or value.startswith(HARNESS_LOG_ROOT + "/"):
        return True
    return posixpath.basename(stripped) in HARNESS_OUTPUT_FILES


def is_answer_like(value: str) -> bool:
    """Opaque values such as hashes, UUIDs and tokens: answers, never specifications."""
    text = value.strip()
    if _HEX.fullmatch(text) or _UUID.fullmatch(text):
        return True
    return bool(
        _TOKEN.fullmatch(text)
        and re.search("[a-z]", text)
        and re.search("[A-Z]", text)
        and re.search(r"\d", text)
    )


def is_flag(value: str) -> bool:
    return bool(FLAG.match(value)) and " " not in value


def _spec_string(value: str) -> str | None:
    text = value.strip()
    if "\n" in text or not 2 <= len(text) <= 120:
        return None
    if not any(char.isalnum() for char in text) or text.lower() in STOP_STRINGS:
        return None
    return text


def _is_stdlib(name: str) -> bool:
    return name in sys.stdlib_module_names or name == "__future__"


class Extractor:
    """Collects literals from every Python file in a task's tests directory."""

    def __init__(
        self,
        modules: list[PyModule],
        env_module_names: set[str],
        tests_module_names: set[str],
        verifier_deps: frozenset[str] = frozenset(),
        grader_basenames: frozenset[str] = frozenset(),
    ) -> None:
        self.modules = [m for m in modules if m.tree is not None]
        self.env_module_names = env_module_names
        self.tests_module_names = tests_module_names
        self.verifier_deps = verifier_deps
        self.grader_basenames = grader_basenames
        self.report = LiteralReport()
        self._seen: set[tuple[str, str, Value, str]] = set()
        self._harness: dict[str, set[int | None]] = {}
        self._input_cache: dict[tuple[str, int | None, int], Corpus] = {}
        self._collecting: set[int] = set()
        self._func: FunctionNode | None = None
        self._written: frozenset[str] | None = None
        self._bindings_cache: dict[int, dict[str, ast.expr]] = {}
        self._env_cache: dict[tuple[str, int | None], dict[str, ast.expr]] = {}
        self._param_cache: dict[tuple[int, str], bool] = {}
        self._compared_ids: set[int] | None = None
        self._call_sites: dict[int, list[tuple[PyModule, FunctionNode | None, ast.Call]]] | None = (
            None
        )

    def _in_harness_scope(self, module: PyModule, func: ast.AST | None) -> bool:
        """Is ``func`` (or module level, for None) harness reporting code?

        A scope that names a harness output path (``/logs/verifier``,
        ``reward.json``, ``ctrf.json``) reads and writes the harness's own result
        files. Keys and strings there describe the grader's report, not the
        agent's output.
        """
        key = str(module.path)
        if key not in self._harness:
            scopes: set[int | None] = set()
            for scope_func, stmt in module.scopes():
                if any(
                    isinstance(node, ast.Constant)
                    and isinstance(node.value, str)
                    and is_path_like(node.value)
                    and is_harness_path(node.value)
                    for node in ast.walk(stmt)
                ):
                    scopes.add(id(scope_func) if scope_func is not None else None)
            self._harness[key] = scopes
        return (id(func) if func is not None else None) in self._harness[key]

    def run(self) -> LiteralReport:
        for module in self.modules:
            self._paths(module)
            self._assert_strings(module)
            self._keys(module)
            self._interface(module)
            self._subprocess_flags(module)
            self._formats(module)
            self._numbers(module)
        return self.report

    # Recording -------------------------------------------------------------

    def _add(
        self,
        bucket: list[Literal],
        module: PyModule,
        kind: str,
        value: Value,
        node: ast.AST,
        context: str = "",
        scope: str | None = None,
        group: str | None = None,
    ) -> None:
        key = (str(module.path), kind, value, context if kind == "number" else (group or ""))
        if key in self._seen:
            return
        self._seen.add(key)
        bucket.append(
            Literal(
                kind=kind,
                value=value,
                path=module.path,
                line=getattr(node, "lineno", 1),
                column=getattr(node, "col_offset", 0) + 1,
                context=context,
                scope=scope,
                group=group,
            )
        )

    # Paths -----------------------------------------------------------------

    def _paths(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            env = self._env(module, func)
            self._paths_in(module, stmt, env, func.name if func else None)

    def _paths_in(
        self,
        module: PyModule,
        node: ast.AST,
        env: dict[str, ast.expr],
        scope: str | None,
        partial: bool = False,
    ) -> None:
        """Record path-like values. ``partial`` marks pieces joined onto an unknown base,
        such as ``"expected.json"`` in ``Path(__file__).parent / "expected.json"``."""
        if is_docstring(node) or isinstance(node, (ast.Import, ast.ImportFrom)):
            return
        if isinstance(node, ast.Assert):
            self._paths_in(module, node.test, env, scope)
            return
        children: list[tuple[ast.AST, bool]] = [(c, False) for c in ast.iter_child_nodes(node)]
        if isinstance(node, ast.Call):
            name = module.call_name(node) or ""
            if name in ENV_GETTERS:
                children = [(arg, False) for arg in node.args[1:]]
            elif name in REGEX_FUNCS or name.endswith(".strptime"):
                children = []
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "strftime":
                children = [(node.func.value, False)]
            elif name.endswith("patch") or name.endswith("patch.object"):
                return
            elif name in PATH_CONSTRUCTORS or (
                isinstance(node.func, ast.Attribute) and node.func.attr == "joinpath"
            ):
                children = [(arg, index > 0) for index, arg in enumerate(node.args)]
                if isinstance(node.func, ast.Attribute):
                    children = [(node.func.value, False)] + [(arg, True) for arg in node.args]
        elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
            children = [(node.left, partial), (node.right, True)]
        if isinstance(node, ast.expr) and not isinstance(node, (ast.Name, ast.Attribute)):
            value = module.resolve(node, env)
            if isinstance(value, str):
                if is_path_like(value):
                    context = "partial" if partial else ""
                    self._add(self.report.paths, module, "path", value, node, context, scope)
                    return
                if isinstance(node, (ast.Constant, ast.JoinedStr)):
                    return
        for child, child_partial in children:
            self._paths_in(module, child, env, scope, child_partial)

    # Strings checked by assertions -----------------------------------------

    def _assert_strings(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            if self._in_harness_scope(module, func):
                continue
            env = self._env(module, func)
            scope = func.name if func else None
            self._func = func
            inputs = self._inputs(module, func, stmt, env)
            for node in ast.walk(stmt):
                # (expression, container_of_alternatives)
                exprs: list[tuple[ast.AST, bool]]
                if isinstance(node, ast.Assert):
                    exprs = [(node.test, False)]
                elif isinstance(node, ast.Call) and _unittest_assert(node):
                    attr = node.func.attr  # type: ignore[attr-defined]
                    if attr in _NEGATIVE_UNITTEST_ASSERTS:
                        continue  # a prohibition: nothing the agent must produce
                    limit = 1 if attr == "assertTrue" else 2
                    exprs = [
                        (arg, attr == "assertIn" and i == 1)
                        for i, arg in enumerate(node.args[:limit])
                    ]
                else:
                    continue
                expanded: set[str] = set()
                for expr, alternatives in exprs:
                    container = self._container(expr, env) if alternatives else None
                    group = _group_id(module, container) if container is not None else None
                    for const, is_key, const_group in self._constants(
                        module, container or expr, env, expanded, group
                    ):
                        self._classify_constant(module, const, scope, is_key, const_group, inputs)

    def _constants(
        self,
        module: PyModule,
        expr: ast.AST,
        env: dict[str, ast.expr],
        expanded: set[str],
        group: str | None = None,
    ) -> list[tuple[ast.Constant, bool, str | None]]:
        """Constants an assertion compares against, with ``True`` for dictionary keys and
        the alternatives group they belong to, if any.

        Arguments of arbitrary calls are skipped: in ``f("input") == "output"`` only
        ``"output"`` is a requirement. Builtins such as ``set()`` and string checks
        such as ``.startswith()`` are looked through. Prohibitions (``not``, ``!=``,
        ``not in``) are skipped: they name what the agent must avoid, not what it must
        produce. Members of a literal collection on the right of ``in`` are
        alternatives: any one of them satisfies the check.
        """
        found: list[tuple[ast.Constant, bool, str | None]] = []
        stack: list[tuple[ast.AST, bool, str | None]] = [(expr, False, group)]
        while stack:
            node, is_key, current = stack.pop()
            if isinstance(node, ast.Constant):
                found.append((node, is_key, current))
            elif isinstance(node, ast.Name):
                target = env.get(node.id)
                if target is not None and node.id not in expanded:
                    expanded.add(node.id)
                    stack.append((target, False, current))
            elif _negated(node):
                continue
            elif isinstance(node, ast.Compare):
                stack.append((node.left, False, current))
                for op, comparator in zip(node.ops, node.comparators, strict=True):
                    container = self._container(comparator, env) if isinstance(op, ast.In) else None
                    if container is not None:
                        stack.append((container, False, _group_id(module, container)))
                    else:
                        stack.append((comparator, False, current))
            elif isinstance(node, ast.FormattedValue):
                # ``f"{x:02d}"``: the format spec renders the grader's own value.
                stack.append((node.value, False, current))
            elif isinstance(node, (ast.GeneratorExp, ast.ListComp, ast.SetComp)):
                if _negated(node.elt):
                    continue  # all(x not in out for x in FORBIDDEN)
                stack.append((node.elt, False, current))
                for generator in node.generators:
                    stack.append((generator.iter, False, current))
                    stack.extend((cond, False, current) for cond in generator.ifs)
            elif isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
                # ``DATA / f"case_{n}.bin"``: path segments are ATL402's business.
                stack.extend(
                    (operand, False, current)
                    for operand in (node.left, node.right)
                    if not isinstance(operand, (ast.Constant, ast.JoinedStr))
                )
            elif isinstance(node, ast.Subscript):
                table = _literal_dict(node.value, env)
                if table is not None:
                    # ``MASSES["Na"]``: a lookup in the grader's own table. The
                    # looked-up values may be expected output; the keys are not.
                    stack.extend((value, False, current) for value in table.values)
                    continue
                stack.append((node.value, False, current))
                if not self._grader_key(module, node.value, node.slice, env):
                    stack.append((node.slice, True, current))
            elif isinstance(node, ast.Dict):
                stack.extend((key, True, current) for key in node.keys if key is not None)
                stack.extend((value, False, current) for value in node.values)
            elif isinstance(node, ast.Call):
                name = module.call_name(node) or ""
                if name in ENV_GETTERS:
                    stack.extend((arg, False, current) for arg in node.args[1:])
                    continue
                if isinstance(node.func, ast.Attribute):
                    stack.append((node.func.value, False, current))
                    attr = node.func.attr
                    if (
                        attr == "get"
                        and node.args
                        and not self._grader_key(module, node.func.value, node.args[0], env)
                    ):
                        stack.append((node.args[0], True, current))
                    elif attr in STRING_CHECK_METHODS:
                        stack.extend((arg, False, current) for arg in node.args)
                    continue
                if name == "any" and len(node.args) == 1 and isinstance(node.args[0], _COMPS):
                    # any(p in out for p in OPTIONS): each option is an alternative.
                    comp = node.args[0]
                    if _negated(comp.elt):
                        continue
                    stack.append((comp.elt, False, current))
                    for generator in comp.generators:
                        options = self._container(generator.iter, env)
                        if options is not None:
                            stack.append((options, False, _group_id(module, options)))
                        else:
                            stack.append((generator.iter, False, current))
                    continue
                if name in PASS_THROUGH_CALLS:
                    stack.extend((arg, False, current) for arg in node.args)
            else:
                stack.extend((child, False, current) for child in ast.iter_child_nodes(node))
        return found

    def _container(self, node: ast.AST, env: dict[str, ast.expr]) -> ast.expr | None:
        """The literal collection ``node`` stands for, if it is one: ``{"a", "b"}``,
        ``("a", "b")``, ``frozenset({...})`` or a name bound to one."""
        seen: set[str] = set()
        while True:
            if isinstance(node, ast.Name) and node.id not in seen:
                seen.add(node.id)
                target = env.get(node.id)
                if target is None:
                    return None
                node = target
            elif (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in ("set", "frozenset", "tuple", "list")
                and len(node.args) == 1
                and not node.keywords
            ):
                node = node.args[0]
            else:
                break
        if isinstance(node, (ast.Set, ast.List, ast.Tuple, ast.Dict)):
            return node
        return None

    def _classify_constant(
        self,
        module: PyModule,
        const: ast.Constant,
        scope: str | None,
        is_key: bool = False,
        group: str | None = None,
        inputs: Corpus | None = None,
    ) -> None:
        value = const.value
        if isinstance(value, bool) or value is None:
            return
        if isinstance(value, (int, float)):
            if significant_digits(value) >= 5:
                self._add(self.report.answers, module, "answer", value, const, scope=scope)
            return
        if not isinstance(value, str) or is_path_like(value) or is_flag(value.strip()):
            return
        if is_answer_like(value):
            self._add(self.report.answers, module, "answer", value.strip(), const, scope=scope)
            return
        for match in _PRINTF_DIGITS.finditer(value):
            digits = int(match.group(1) or match.group(2))
            self._add(self.report.numbers, module, "number", digits, const, "rounding", scope)
        text = _spec_string(value)
        if text is not None and not _supplied(inputs, text):
            context = "key" if is_key else "asserted value"
            self._add(self.report.strings, module, "string", text, const, context, scope, group)

    # Test inputs -------------------------------------------------------------

    def _inputs(
        self,
        module: PyModule,
        func: ast.AST | None,
        stmt: ast.AST,
        env: dict[str, ast.expr],
    ) -> Corpus:
        """Strings the test itself feeds to the code under test in this scope.

        A value the test passes in and then expects back (a key in an input
        snapshot, text the agent's parser must echo) is not something the agent
        has to guess. Only calls that hand data to the code under test count:
        see :meth:`_is_input_call`. Calls inside an ``assert`` are left out.
        """
        key = (str(module.path), id(func) if func is not None else None, id(stmt))
        cached = self._input_cache.get(key)
        if cached is not None:
            return cached
        texts: list[str] = []
        asserts = {
            id(sub)
            for node in ast.walk(stmt)
            if isinstance(node, ast.Assert)
            for sub in ast.walk(node)
        }
        for node in ast.walk(stmt):
            if not isinstance(node, ast.Call) or id(node) in asserts:
                continue
            if not self._is_input_call(module, node):
                continue
            for arg in [*node.args, *(kw.value for kw in node.keywords)]:
                self._collect_strings(module, arg, env, texts, set(), 0)
        corpus = Corpus("", texts)
        self._input_cache[key] = corpus
        return corpus

    def _is_input_call(self, module: PyModule, node: ast.Call) -> bool:
        """Does this call hand its arguments to the code under test?

        Yes for the agent's own modules, command lines run with ``subprocess`` and
        test helpers that neither assert nor look keys up by a parameter (a helper
        such as ``field(row, "total")`` reads the agent's output; it does not feed
        it). Methods on runtime objects are not counted: ``df.groupby("region")``
        names a column the agent must produce.
        """
        if _unittest_assert(node):
            return False
        helper = self._local_function(module, node)
        if helper is not None:
            return not _asserts(helper[1]) and not _reads_by_parameter(helper[1])
        name = module.call_name(node) or ""
        if name in SUBPROCESS_CALLS or name in _HTTP_CALLS:
            return True  # a command line, or a request body sent to the agent's service
        top = name.split(".")[0]
        if not top or (top in _BUILTIN_NAMES and "." not in name):
            return False
        return top in self.env_module_names or top in self.tests_module_names

    def _collect_strings(
        self,
        module: PyModule,
        node: ast.AST,
        env: dict[str, ast.expr],
        texts: list[str],
        seen: set[str],
        depth: int,
    ) -> None:
        if depth > 4:
            return
        for sub in ast.walk(node):
            if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                texts.append(sub.value)
            elif isinstance(sub, ast.Name) and sub.id not in seen:
                seen.add(sub.id)
                target = env.get(sub.id)
                if target is not None:
                    self._collect_strings(module, target, env, texts, seen, depth + 1)
            elif isinstance(sub, ast.Call):
                helper = self._local_function(module, sub)
                if helper is not None and id(helper[1]) not in self._collecting:
                    self._collecting.add(id(helper[1]))
                    try:
                        helper_module, helper_func = helper
                        helper_env = self._env(helper_module, helper_func)
                        for ret in ast.walk(helper_func):
                            if isinstance(ret, ast.Return) and ret.value is not None:
                                self._collect_strings(
                                    helper_module, ret.value, helper_env, texts, set(), depth + 1
                                )
                    finally:
                        self._collecting.discard(id(helper[1]))

    def _local_function(
        self, module: PyModule, call: ast.Call
    ) -> tuple[PyModule, FunctionNode] | None:
        """The test-side function a call invokes: one defined in this module (or a
        method called on ``self``/``cls``), or one imported from another tests module."""
        func = call.func
        if isinstance(func, ast.Name):
            if func.id in module.functions:
                return module, module.functions[func.id]
            target = module.aliases.get(func.id)
            if target and "." in target:
                source, _, attr = target.rpartition(".")
                for other in self.modules:
                    if other.path.stem == source.split(".")[-1] and attr in other.functions:
                        return other, other.functions[attr]
            return None
        if (
            isinstance(func, ast.Attribute)
            and isinstance(func.value, ast.Name)
            and func.value.id in ("self", "cls")
            and func.attr in module.functions
        ):
            return module, module.functions[func.attr]
        return None

    def _grader_owned(
        self, module: PyModule, base: ast.AST, env: dict[str, ast.expr], depth: int = 0
    ) -> bool:
        """Does the indexed object come from the grader itself: a literal the test
        builds, or data loaded from a file that ships in tests/?"""
        if depth > 4:
            return False
        if isinstance(base, (ast.Dict, ast.List, ast.Tuple, ast.DictComp, ast.ListComp)):
            return True
        if isinstance(base, ast.Name):
            target = env.get(base.id)
            return target is not None and self._grader_owned(module, target, env, depth + 1)
        if isinstance(base, ast.Subscript):
            return self._grader_owned(module, base.value, env, depth + 1)
        if isinstance(base, ast.Call):
            helper = self._local_function(module, base)
            if helper is not None and self._returns_grader_data(*helper, depth + 1):
                return True
        for node in ast.walk(base):
            value = module.resolve(node, env) if isinstance(node, ast.expr) else None
            if isinstance(value, str) and is_path_like(value):
                stripped = value.rstrip("/")
                if stripped.startswith(("/tests/", "/solution/")) or (
                    posixpath.basename(stripped) in self.grader_basenames
                ):
                    return True
        return False

    def _returns_grader_data(self, module: PyModule, func: FunctionNode, depth: int) -> bool:
        """Does a test helper return data the grader built itself, such as
        ``def _expected(): return {"wt": ..., "n_mutants": ...}``?

        Every ``return`` must be a dictionary the helper builds, or data loaded
        from a file under tests/. A helper that returns a tuple (``return data,
        None``) or the agent's parsed output is not followed. Keys the helper
        itself reads from the agent's output are still reported from its body.
        """
        returns = [
            node.value
            for node in ast.walk(func)
            if isinstance(node, ast.Return) and node.value is not None
        ]
        if not returns or depth > 4:
            return False
        env = self._env(module, func)
        for value in returns:
            target = value
            if isinstance(target, ast.Name):
                target = env.get(target.id, target)
            if isinstance(target, (ast.List, ast.Tuple, ast.ListComp)):
                return False
            if isinstance(value, ast.Constant) and value.value is None:
                continue
            if not self._grader_owned(module, value, env, depth + 1):
                return False
        return True

    # Grader-internal data ------------------------------------------------------

    def _grader_key(
        self, module: PyModule, base: ast.AST, key: ast.AST, env: dict[str, ast.expr]
    ) -> bool:
        """Is ``base[key]`` the grader reading its own data rather than the agent's?

        True when the base is grader-owned (see :meth:`_grader_owned`), or when the
        tests build dictionaries with this key themselves (worker requests, result
        records, oracle parameters) and the base cannot be traced to anything the
        agent produced.
        """
        if self._grader_owned(module, base, env):
            return True
        if not (isinstance(key, ast.Constant) and isinstance(key.value, str)):
            return False
        if key.value not in self._written_keys():
            return False
        return not self._touches_agent(module, self._func, base, env, 0, set())

    def _written_keys(self) -> frozenset[str]:
        """String keys the tests put into dictionaries they build themselves."""
        if self._written is None:
            keys: set[str] = set()
            for module in self.modules:
                assert module.tree is not None
                for node in ast.walk(module.tree):
                    if isinstance(node, ast.Dict):
                        keys.update(
                            k.value
                            for k in node.keys
                            if isinstance(k, ast.Constant) and isinstance(k.value, str)
                        )
                    elif (
                        isinstance(node, ast.Subscript)
                        and isinstance(node.ctx, ast.Store)
                        and isinstance(node.slice, ast.Constant)
                        and isinstance(node.slice.value, str)
                    ):
                        keys.add(node.slice.value)
                    elif (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Name)
                        and node.func.id == "dict"
                    ):
                        keys.update(kw.arg for kw in node.keywords if kw.arg)
            self._written = frozenset(keys)
        return self._written

    def _touches_agent(
        self,
        module: PyModule,
        func: FunctionNode | None,
        node: ast.AST,
        env: dict[str, ast.expr],
        depth: int,
        seen: set[str],
    ) -> bool:
        """Can ``node`` be traced to something the agent produced: a file outside
        tests/, a command's output, the agent's own code, or a pytest fixture?

        Unknown origins that are not traceable this way (a dispatch table calling a
        worker handler, a callback) count as grader data.
        """
        if depth > 6:
            return False
        bindings = self._bindings(func)
        params = _params(func) if func is not None else set()
        for sub in ast.walk(node):
            if isinstance(sub, ast.Name):
                if sub.id in seen:
                    continue
                seen.add(sub.id)
                target = env.get(sub.id) or bindings.get(sub.id)
                if target is not None:
                    if self._touches_agent(module, func, target, env, depth + 1, seen):
                        return True
                elif (
                    func is not None
                    and sub.id in params
                    and self._param_touches_agent(module, func, sub.id, depth + 1)
                ):
                    return True
            elif isinstance(sub, ast.Call):
                name = module.call_name(sub) or ""
                if (
                    name in SUBPROCESS_CALLS
                    or name in _HTTP_CALLS
                    or name.split(".")[0] in self.env_module_names
                ):
                    return True  # a command's output, a service response, agent code
                helper = self._local_function(module, sub)
                if helper is not None and id(helper[1]) not in self._collecting:
                    helper_module, helper_func = helper
                    helper_env = self._env(helper_module, helper_func)
                    self._collecting.add(id(helper_func))
                    try:
                        for ret in ast.walk(helper_func):
                            if (
                                isinstance(ret, ast.Return)
                                and ret.value is not None
                                and self._touches_agent(
                                    helper_module,
                                    helper_func,
                                    ret.value,
                                    helper_env,
                                    depth + 1,
                                    set(),
                                )
                            ):
                                return True
                    finally:
                        self._collecting.discard(id(helper_func))
            elif isinstance(sub, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                value = module.resolve(sub, env)
                if isinstance(value, str) and is_path_like(value) and not self._grader_path(value):
                    return True
        return False

    def _env(self, module: PyModule, func: FunctionNode | None) -> dict[str, ast.expr]:
        key = (str(module.path), id(func) if func is not None else None)
        env = self._env_cache.get(key)
        if env is None:
            env = self._env_cache[key] = module.env_for(func)
        return env

    def _grader_path(self, value: str) -> bool:
        stripped = value.rstrip("/")
        return stripped.startswith(("/tests/", "/solution/", "/logs/")) or (
            posixpath.basename(stripped) in self.grader_basenames
        )

    def _param_touches_agent(
        self, module: PyModule, func: FunctionNode, param: str, depth: int
    ) -> bool:
        """Does any caller pass agent data in ``param``? Parameters of test
        functions and fixtures are pytest fixtures, which may read the agent's
        output, so they count as agent data."""
        if func.name.startswith("test") or any(
            "fixture" in ast.unparse(d) for d in func.decorator_list
        ):
            return True
        key = (id(func), param)
        if key in self._param_cache:
            return self._param_cache[key]
        self._param_cache[key] = False  # break cycles between mutually calling helpers
        result = self._trace_param(func, param, depth)
        self._param_cache[key] = result
        return result

    def _trace_param(self, func: FunctionNode, param: str, depth: int) -> bool:
        positional = [a.arg for a in [*func.args.posonlyargs, *func.args.args]]
        for caller_module, caller_func, call in self._sites().get(id(func), []):
            arg: ast.AST | None = None
            offset = 1 if positional and positional[0] in ("self", "cls") else 0
            if param in positional:
                index = positional.index(param) - offset
                if 0 <= index < len(call.args) and not isinstance(call.args[index], ast.Starred):
                    arg = call.args[index]
            arg = next((kw.value for kw in call.keywords if kw.arg == param), arg)
            if arg is None:
                continue
            caller_env = self._env(caller_module, caller_func)
            if self._touches_agent(caller_module, caller_func, arg, caller_env, depth, set()):
                return True
        return False

    def _sites(self) -> dict[int, list[tuple[PyModule, FunctionNode | None, ast.Call]]]:
        """Every call of a tests-side function, keyed by the called function."""
        if self._call_sites is None:
            sites: dict[int, list[tuple[PyModule, FunctionNode | None, ast.Call]]] = {}
            for module in self.modules:
                for func, stmt in module.scopes():
                    for node in ast.walk(stmt):
                        if isinstance(node, ast.Call):
                            helper = self._local_function(module, node)
                            if helper is not None:
                                sites.setdefault(id(helper[1]), []).append((module, func, node))
            self._call_sites = sites
        return self._call_sites

    def _bindings(self, func: FunctionNode | None) -> dict[str, ast.expr]:
        """Names bound in ``func`` other than by a plain ``x = ...``: tuple
        unpacking, ``for``/``with`` targets, comprehension and lambda variables.
        Each maps to the expression it was taken from."""
        if func is None:
            return {}
        cached = self._bindings_cache.get(id(func))
        if cached is not None:
            return cached
        bindings: dict[str, ast.expr] = {}

        def bind(target: ast.AST, value: ast.expr) -> None:
            for name in ast.walk(target):
                if isinstance(name, ast.Name):
                    bindings.setdefault(name.id, value)

        for node in ast.walk(func):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if not isinstance(target, ast.Name):
                        bind(target, node.value)
            elif isinstance(node, (ast.For, ast.AsyncFor, ast.comprehension)):
                bind(node.target, node.iter)
            elif isinstance(node, (ast.With, ast.AsyncWith)):
                for item in node.items:
                    if item.optional_vars is not None:
                        bind(item.optional_vars, item.context_expr)
            elif isinstance(node, ast.NamedExpr):
                bind(node.target, node.value)
            elif isinstance(node, ast.Call):
                lambdas = [
                    a
                    for a in [*node.args, *(k.value for k in node.keywords)]
                    if isinstance(a, ast.Lambda)
                ]
                others = [a for a in node.args if not isinstance(a, ast.Lambda)]
                for lam in lambdas:
                    if others:
                        for arg in lam.args.args:
                            bindings.setdefault(arg.arg, others[0])
        self._bindings_cache[id(func)] = bindings
        return bindings

    def _keys(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            if func is None or self._in_harness_scope(module, func):
                continue
            env = self._env(module, func)
            self._func = func
            for node in ast.walk(stmt):
                key: ast.AST | None = None
                base: ast.AST | None = None
                if isinstance(node, ast.Subscript):
                    if isinstance(node.ctx, (ast.Store, ast.Del)):
                        continue  # the test writes this key into its own dict
                    if module.canonical(node.value) in ("os.environ", "sys.modules", "environ"):
                        continue
                    key, base = node.slice, node.value
                elif (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "get"
                    and node.args
                    and module.canonical(node.func.value) not in ("os.environ", "environ")
                ):
                    key, base = node.args[0], node.func.value
                if base is None or key is None or self._grader_key(module, base, key, env):
                    continue
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    text = _spec_string(key.value)
                    if text and not is_path_like(text):
                        self._add(
                            self.report.strings, module, "string", text, key, "key", func.name
                        )

    # Interface: agent modules, imported names, attributes --------------------

    def _is_agent_module(self, top: str) -> bool:
        if top in self.env_module_names:
            return True
        if top in self.tests_module_names or top == "conftest":
            return False
        if top.lower() in self.verifier_deps:
            return False  # installed by the grader's own image or test script
        return not (_is_stdlib(top) or top in KNOWN_THIRD_PARTY)

    def _interface(self, module: PyModule) -> None:
        assert module.tree is not None
        aliases: dict[str, str] = {}
        for node in ast.walk(module.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    top = alias.name.split(".")[0]
                    if self._is_agent_module(top):
                        self._agent_import(module, top, node)
                        aliases[alias.asname or top] = alias.name
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                top = node.module.split(".")[0]
                if self._is_agent_module(top):
                    self._agent_import(module, top, node)
                    for alias in node.names:
                        if alias.name != "*":
                            self._add(
                                self.report.names,
                                module,
                                "name",
                                alias.name,
                                node,
                                f"imported from `{node.module}`",
                            )
            elif isinstance(node, ast.Assign) and isinstance(node.value, ast.Call):
                name = module.call_name(node.value)
                if name == "importlib.import_module" and node.value.args:
                    target = node.value.args[0]
                    if isinstance(target, ast.Constant) and isinstance(target.value, str):
                        top = target.value.split(".")[0]
                        if self._is_agent_module(top):
                            self._agent_import(module, top, node)
                            for tgt in node.targets:
                                if isinstance(tgt, ast.Name):
                                    aliases[tgt.id] = target.value
        if not aliases:
            return
        for node in ast.walk(module.tree):
            if (
                isinstance(node, ast.Attribute)
                and isinstance(node.value, ast.Name)
                and node.value.id in aliases
                and not node.attr.startswith("_")
            ):
                owner = aliases[node.value.id]
                self._add(
                    self.report.names, module, "name", node.attr, node, f"attribute of `{owner}`"
                )

    def _agent_import(self, module: PyModule, top: str, node: ast.AST) -> None:
        self._add(self.report.agent_imports, module, "import", top, node)
        if top not in self.env_module_names:
            self._add(self.report.modules, module, "module", top, node)

    # CLI flags passed to the agent's program ---------------------------------

    def _subprocess_flags(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            env = self._env(module, func)
            for node in ast.walk(stmt):
                if not (isinstance(node, ast.Call) and node.args):
                    continue
                if module.call_name(node) not in SUBPROCESS_CALLS:
                    continue
                tokens = self._command_tokens(module, node.args[0], env)
                for flag, where in _program_flags(tokens):
                    self._add(self.report.flags, module, "flag", flag, where)

    def _command_tokens(
        self, module: PyModule, first: ast.AST, env: dict[str, ast.expr]
    ) -> list[tuple[str | None, ast.AST, bool]]:
        """(resolved token or None, node, is_interpreter_reference)."""
        if isinstance(first, (ast.List, ast.Tuple)):
            tokens: list[tuple[str | None, ast.AST, bool]] = []
            for element in first.elts:
                if isinstance(element, ast.Starred):
                    return []
                value = module.resolve(element, env)
                interpreter = module.canonical(element) == "sys.executable"
                tokens.append((value if isinstance(value, str) else None, element, interpreter))
            return tokens
        value = module.resolve(first, env)
        if not isinstance(value, str):
            return []
        try:
            words = shlex.split(value)
        except ValueError:
            words = value.split()
        return [(word, first, False) for word in words]

    # Formats -----------------------------------------------------------------

    def _formats(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            env = self._env(module, func)
            for node in ast.walk(stmt):
                if not isinstance(node, ast.Call):
                    continue
                name = module.call_name(node) or ""
                pattern_node: ast.AST | None = None
                context = "regex"
                if name in REGEX_FUNCS and node.args:
                    pattern_node = node.args[0]
                elif _unittest_assert(node) and node.func.attr in (  # type: ignore[attr-defined]
                    "assertRegex",
                    "assertNotRegex",
                ):
                    pattern_node = node.args[1] if len(node.args) > 1 else None
                elif name.endswith(".strptime") and len(node.args) > 1:
                    pattern_node, context = node.args[1], "strftime"
                elif (
                    isinstance(node.func, ast.Attribute)
                    and node.func.attr == "strftime"
                    and node.args
                ):
                    pattern_node, context = node.args[0], "strftime"
                if pattern_node is None:
                    continue
                pattern = module.resolve(pattern_node, env)
                if not isinstance(pattern, str) or not pattern.strip():
                    continue
                if context == "strftime" and "%" not in pattern:
                    continue
                self._add(self.report.formats, module, "format", pattern, pattern_node, context)

    # Numeric limits ----------------------------------------------------------

    def _numbers(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            env = self._env(module, func)
            scope = func.name if func else None
            for node in ast.walk(stmt):
                if isinstance(node, ast.Call):
                    self._call_numbers(module, node, env, scope)
                elif isinstance(node, ast.Compare) and len(node.ops) == 1:
                    self._compare_numbers(module, node, env, scope)
                elif (
                    isinstance(node, ast.FormattedValue)
                    and isinstance(node.format_spec, ast.JoinedStr)
                    and id(node) in self._compared()
                ):
                    spec = "".join(
                        str(v.value) for v in node.format_spec.values if isinstance(v, ast.Constant)
                    )
                    match = re.fullmatch(r"[^.]*\.(\d+)f", spec)
                    if match:
                        digits = int(match.group(1))
                        self._add(
                            self.report.numbers, module, "number", digits, node, "rounding", scope
                        )

    def _compared(self) -> set[int]:
        """Ids of nodes that feed a comparison: an operand of ``==``, ``!=``, ``in``
        or ``not in``, an argument of ``.startswith()`` and similar, or a compared
        argument of a unittest assertion, followed through names and through the
        return values of test helpers.

        ``f"{x:.2f}"`` is a rounding rule only when the text it builds is compared
        with something. In a failure message, a log line or a report it is just
        how the grader prints a number.
        """
        if self._compared_ids is not None:
            return self._compared_ids
        ids: set[int] = set()
        pending: list[tuple[PyModule, FunctionNode | None, ast.AST]] = []
        for module in self.modules:
            for func, stmt in module.scopes():
                for node in ast.walk(stmt):
                    roots: list[ast.AST] = []
                    if isinstance(node, ast.Compare) and all(
                        isinstance(op, (ast.Eq, ast.NotEq, ast.In, ast.NotIn)) for op in node.ops
                    ):
                        roots = [node.left, *node.comparators]
                    elif isinstance(node, ast.Call) and _unittest_assert(node):
                        roots = list(node.args[:2])
                    elif (
                        isinstance(node, ast.Call)
                        and isinstance(node.func, ast.Attribute)
                        and node.func.attr in STRING_CHECK_METHODS
                    ):
                        roots = list(node.args)
                    pending.extend((module, func, root) for root in roots)
        followed: set[tuple[int, str]] = set()
        visited_helpers: set[int] = set()
        while pending:
            module, func, root = pending.pop()
            env = self._env(module, func)
            for sub in ast.walk(root):
                if id(sub) in ids:
                    continue
                ids.add(id(sub))
                if isinstance(sub, ast.Name) and (id(func), sub.id) not in followed:
                    followed.add((id(func), sub.id))
                    target = env.get(sub.id)
                    if target is not None:
                        pending.append((module, func, target))
                elif isinstance(sub, ast.Call):
                    helper = self._local_function(module, sub)
                    if helper is not None and id(helper[1]) not in visited_helpers:
                        visited_helpers.add(id(helper[1]))
                        pending.extend(
                            (helper[0], helper[1], ret.value)
                            for ret in ast.walk(helper[1])
                            if isinstance(ret, ast.Return) and ret.value is not None
                        )
        self._compared_ids = ids
        return ids

    def _number(
        self, module: PyModule, node: ast.AST | None, env: dict[str, ast.expr]
    ) -> float | None:
        value = module.resolve(node, env) if node is not None else None
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            return value
        return None

    def _call_numbers(
        self, module: PyModule, node: ast.Call, env: dict[str, ast.expr], scope: str | None
    ) -> None:
        for keyword in node.keywords:
            if keyword.arg in TOLERANCE_KWARGS or keyword.arg in ROUNDING_KWARGS:
                value = self._number(module, keyword.value, env)
                if value is not None:
                    context = "tolerance" if keyword.arg in TOLERANCE_KWARGS else "rounding"
                    self._add(
                        self.report.numbers, module, "number", value, keyword.value, context, scope
                    )
        name = module.call_name(node)
        if name == "round" and len(node.args) == 2:
            value = self._number(module, node.args[1], env)
            if value is not None:
                self._add(
                    self.report.numbers, module, "number", value, node.args[1], "rounding", scope
                )
        if (
            _unittest_assert(node)
            and node.func.attr in ("assertAlmostEqual", "assertNotAlmostEqual")  # type: ignore[attr-defined]
            and len(node.args) >= 3
        ):
            value = self._number(module, node.args[2], env)
            if value is not None:
                self._add(
                    self.report.numbers, module, "number", value, node.args[2], "rounding", scope
                )

    def _compare_numbers(
        self, module: PyModule, node: ast.Compare, env: dict[str, ast.expr], scope: str | None
    ) -> None:
        op = node.ops[0]
        pairs = ((node.left, node.comparators[0], False), (node.comparators[0], node.left, True))
        for side, other, side_is_right in pairs:
            value = self._number(module, other, env)
            if value is None or self._number(module, side, env) is not None:
                continue
            text = ast.unparse(side).lower()
            if isinstance(op, (ast.Eq, ast.NotEq)):
                if re.search(r"\b(returncode|exit_code|exitcode)\b", text) and value != 0:
                    self._add(
                        self.report.numbers, module, "number", value, other, "exit code", scope
                    )
                elif "status_code" in text and value != 200:
                    self._add(
                        self.report.numbers, module, "number", value, other, "status code", scope
                    )
            upper_bound = (
                isinstance(op, (ast.Lt, ast.LtE))
                if not side_is_right
                else isinstance(op, (ast.Gt, ast.GtE))
            )
            if upper_bound and any(hint in text for hint in TIME_HINTS):
                self._add(self.report.numbers, module, "number", value, other, "time limit", scope)


def _unittest_assert(node: ast.Call) -> bool:
    func = node.func
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
        and func.attr.startswith("assert")
    )


def _negated(node: ast.AST) -> bool:
    """Is ``node`` a prohibition: ``not x``, ``a != b``, ``a not in b``, ``a is not b``?"""
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
        return True
    return isinstance(node, ast.Compare) and all(
        isinstance(op, (ast.NotEq, ast.NotIn, ast.IsNot)) for op in node.ops
    )


def _group_id(module: PyModule, node: ast.AST) -> str:
    return f"{module.path}:{getattr(node, 'lineno', 0)}:{getattr(node, 'col_offset', 0)}"


def _literal_dict(node: ast.AST, env: dict[str, ast.expr]) -> ast.Dict | None:
    seen: set[str] = set()
    while isinstance(node, ast.Name) and node.id not in seen:
        seen.add(node.id)
        target = env.get(node.id)
        if target is None:
            return None
        node = target
    return node if isinstance(node, ast.Dict) else None


def _params(func: FunctionNode) -> set[str]:
    args = func.args
    names = [*args.posonlyargs, *args.args, *args.kwonlyargs]
    names += [a for a in (args.vararg, args.kwarg) if a is not None]
    return {a.arg for a in names}


def _supplied(inputs: Corpus | None, text: str) -> bool:
    return inputs is not None and inputs.contains_token(text)


def _asserts(func: FunctionNode) -> bool:
    return any(
        isinstance(node, ast.Assert) or (isinstance(node, ast.Call) and _unittest_assert(node))
        for node in ast.walk(func)
    )


def _reads_by_parameter(func: FunctionNode) -> bool:
    """Does the function index something with one of its own parameters
    (``row[name]``, ``data.get(key)``, ``getattr(obj, attr)``)?"""
    params = {a.arg for a in [*func.args.posonlyargs, *func.args.args, *func.args.kwonlyargs]}
    for node in ast.walk(func):
        key: ast.AST | None = None
        if isinstance(node, ast.Subscript):
            key = node.slice
        elif isinstance(node, ast.Call) and node.args:
            if isinstance(node.func, ast.Attribute) and node.func.attr == "get":
                key = node.args[0]
            elif isinstance(node.func, ast.Name) and node.func.id in ("getattr", "hasattr"):
                key = node.args[1] if len(node.args) > 1 else None
        if isinstance(key, ast.Name) and key.id in params:
            return True
    return False


def _program_flags(tokens: list[tuple[str | None, ast.AST, bool]]) -> list[tuple[str, ast.AST]]:
    """CLI flags that belong to the agent's program rather than to an interpreter or tool."""
    if not tokens:
        return []
    first, _, is_interpreter = tokens[0]
    index = 1
    program: str | None = first
    if is_interpreter or (first is not None and INTERPRETERS.fullmatch(posixpath.basename(first))):
        program = None
        while index < len(tokens):
            value = tokens[index][0]
            if value == "-m" and index + 1 < len(tokens):
                program = tokens[index + 1][0]
                index += 2
                break
            if value == "-c":
                return []
            if value is not None and value.startswith("-"):
                index += 1
                continue
            program = value
            index += 1
            break
    if program is not None and posixpath.basename(program) in SYSTEM_TOOLS:
        return []
    flags: list[tuple[str, ast.AST]] = []
    for value, node, _ in tokens[index:]:
        if value is not None and is_flag(value) and value not in ("-", "--"):
            flags.append((value.split("=", 1)[0], node))
    return flags


def extract(
    modules: list[PyModule],
    env_module_names: set[str],
    tests_module_names: set[str],
    verifier_deps: frozenset[str] = frozenset(),
    grader_basenames: frozenset[str] = frozenset(),
) -> LiteralReport:
    return Extractor(
        modules, env_module_names, tests_module_names, verifier_deps, grader_basenames
    ).run()
