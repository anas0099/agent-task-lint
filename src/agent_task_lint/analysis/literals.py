"""Extract the literal values a grader checks, using the Python AST.

The output feeds two rule families:

* unstated requirements: strings, paths, interface names, CLI flags, output
  formats and numeric limits that the tests check and the instruction may not state;
* leakage: answer-like literals (hashes, tokens, precise numbers) that should not
  appear anywhere the agent can read.
"""

from __future__ import annotations

import ast
import posixpath
import re
import shlex
import sys
from dataclasses import dataclass, field
from pathlib import Path

from agent_task_lint.analysis.pyast import (
    ENV_GETTERS,
    PATH_CONSTRUCTORS,
    REGEX_FUNCS,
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


@dataclass(frozen=True)
class Literal:
    kind: str
    value: Value
    path: Path
    line: int
    column: int
    context: str = ""
    scope: str | None = None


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
    ) -> None:
        key = (str(module.path), kind, value, context if kind == "number" else "")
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
            )
        )

    # Paths -----------------------------------------------------------------

    def _paths(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            env = module.env_for(func)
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
            env = module.env_for(func)
            scope = func.name if func else None
            for node in ast.walk(stmt):
                if isinstance(node, ast.Assert):
                    exprs: list[ast.AST] = [node.test]
                elif isinstance(node, ast.Call) and _unittest_assert(node):
                    limit = 1 if node.func.attr in ("assertTrue", "assertFalse") else 2  # type: ignore[attr-defined]
                    exprs = list(node.args[:limit])
                else:
                    continue
                expanded: set[str] = set()
                for expr in exprs:
                    for const, is_key in self._constants(module, expr, env, expanded):
                        self._classify_constant(module, const, scope, is_key)

    def _constants(
        self, module: PyModule, expr: ast.AST, env: dict[str, ast.expr], expanded: set[str]
    ) -> list[tuple[ast.Constant, bool]]:
        """Constants an assertion compares against, with ``True`` for dictionary keys.

        Arguments of arbitrary calls are skipped: in ``f("input") == "output"`` only
        ``"output"`` is a requirement. Builtins such as ``set()`` and string checks
        such as ``.startswith()`` are looked through.
        """
        found: list[tuple[ast.Constant, bool]] = []
        stack: list[tuple[ast.AST, bool]] = [(expr, False)]
        while stack:
            node, is_key = stack.pop()
            if isinstance(node, ast.Constant):
                found.append((node, is_key))
            elif isinstance(node, ast.Name):
                target = env.get(node.id)
                if target is not None and node.id not in expanded:
                    expanded.add(node.id)
                    stack.append((target, False))
            elif isinstance(node, ast.Subscript):
                stack.append((node.value, False))
                if not self._grader_owned(module, node.value, env):
                    stack.append((node.slice, True))
            elif isinstance(node, ast.Dict):
                stack.extend((key, True) for key in node.keys if key is not None)
                stack.extend((value, False) for value in node.values)
            elif isinstance(node, ast.Call):
                name = module.call_name(node) or ""
                if name in ENV_GETTERS:
                    stack.extend((arg, False) for arg in node.args[1:])
                    continue
                if isinstance(node.func, ast.Attribute):
                    stack.append((node.func.value, False))
                    attr = node.func.attr
                    if (
                        attr == "get"
                        and node.args
                        and not self._grader_owned(module, node.func.value, env)
                    ):
                        stack.append((node.args[0], True))
                    elif attr in STRING_CHECK_METHODS:
                        stack.extend((arg, False) for arg in node.args)
                    continue
                if name in PASS_THROUGH_CALLS:
                    stack.extend((arg, False) for arg in node.args)
            else:
                stack.extend((child, False) for child in ast.iter_child_nodes(node))
        return found

    def _classify_constant(
        self, module: PyModule, const: ast.Constant, scope: str | None, is_key: bool = False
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
        if text is not None:
            context = "key" if is_key else "asserted value"
            self._add(self.report.strings, module, "string", text, const, context, scope)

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
        for node in ast.walk(base):
            value = module.resolve(node, env) if isinstance(node, ast.expr) else None
            if isinstance(value, str) and is_path_like(value):
                stripped = value.rstrip("/")
                if stripped.startswith(("/tests/", "/solution/")) or (
                    posixpath.basename(stripped) in self.grader_basenames
                ):
                    return True
        return False

    def _keys(self, module: PyModule) -> None:
        for func, stmt in module.scopes():
            if func is None or self._in_harness_scope(module, func):
                continue
            env = module.env_for(func)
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
                if base is not None and self._grader_owned(module, base, env):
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
            env = module.env_for(func)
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
            env = module.env_for(func)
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
            env = module.env_for(func)
            scope = func.name if func else None
            for node in ast.walk(stmt):
                if isinstance(node, ast.Call):
                    self._call_numbers(module, node, env, scope)
                elif isinstance(node, ast.Compare) and len(node.ops) == 1:
                    self._compare_numbers(module, node, env, scope)
                elif isinstance(node, ast.FormattedValue) and isinstance(
                    node.format_spec, ast.JoinedStr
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
