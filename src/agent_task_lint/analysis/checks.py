"""Classify what each grader test actually checks.

Every assertion is put in one bucket:

* ``trivial``   always true (``assert True``, ``assert (x, "msg")``, ``assert x == x``)
* ``existence`` only checks that a path exists or is non-empty
* ``exit``      only checks a process exit code or an HTTP status code
* ``content``   anything else, which we assume inspects real output

Assertions inside a ``try`` whose broad ``except`` swallows the failure, or inside
``contextlib.suppress(...)``, are marked *neutralized*: they can never fail the test.
A handler does not swallow when it re-raises, fails the test, returns a failing
verdict (``return False``, ``return {"score": False, ...}``, ``return Score(0)``)
or records the failure (``errors.append(exc)``, ``error = exc``, ``passed = False``),
because the grader still sees the failure.
"""

from __future__ import annotations

import ast
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from agent_task_lint.analysis.pyast import (
    EXISTENCE_CALLS,
    EXISTENCE_METHODS,
    EXIT_ATTRS,
    SIZE_CALLS,
    FunctionNode,
    PyModule,
    TestFunc,
)

BROAD_EXCEPTIONS = frozenset({"Exception", "BaseException", "AssertionError"})
SKIP_MARKERS = frozenset(
    {
        "pytest.mark.skip",
        "pytest.mark.skipif",
        "pytest.mark.xfail",
        "unittest.skip",
        "unittest.skipIf",
        "unittest.skipUnless",
        "unittest.expectedFailure",
    }
)
UNCONDITIONAL_SKIPS = frozenset({"pytest.mark.skip", "pytest.mark.xfail", "unittest.skip"})
SKIP_CALLS = frozenset({"pytest.skip", "pytest.xfail", "pytest.importorskip"})
RAISES_CALLS = frozenset({"pytest.raises", "pytest.warns", "pytest.fail"})
UNITTEST_RAISES = frozenset({"assertRaises", "assertRaisesRegex", "assertWarns", "fail"})
EXIT_NAMES = frozenset({"returncode", "exit_code", "exitcode", "rc"})


@dataclass
class AssertInfo:
    node: ast.AST
    category: str
    neutralized: bool = False


@dataclass
class Swallow:
    """A broad exception handler or ``suppress`` block that hides failures."""

    node: ast.AST
    description: str
    body: list[ast.stmt]


@dataclass
class TestSummary:
    __test__ = False  # not a pytest test class
    module: PyModule
    func: TestFunc
    asserts: list[AssertInfo] = field(default_factory=list)
    raises: bool = False
    helper_checks: bool = False
    exit_via_check: bool = False
    skipped: bool = False

    def categories(self) -> set[str]:
        """Effective check categories, ignoring neutralized and trivial assertions."""
        found = {a.category for a in self.asserts if not a.neutralized and a.category != "trivial"}
        if self.raises or self.helper_checks:
            found.add("content")
        if self.exit_via_check:
            found.add("exit")
        return found

    @property
    def has_any_check(self) -> bool:
        return bool(self.asserts) or self.raises or self.helper_checks or self.exit_via_check


def _is_numeric_constant(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    )


def _mentions_exit(node: ast.AST) -> bool:
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute) and child.attr in EXIT_ATTRS:
            return True
        if isinstance(child, ast.Name) and child.id in EXIT_NAMES:
            return True
    return False


def _is_size_check(module: PyModule, node: ast.AST) -> bool:
    if isinstance(node, ast.Attribute) and node.attr == "st_size":
        return True
    if isinstance(node, ast.Call):
        name = module.call_name(node)
        if name in SIZE_CALLS:
            return True
        if name == "len" and len(node.args) == 1 and isinstance(node.args[0], ast.Call):
            inner = node.args[0].func
            if isinstance(inner, ast.Attribute) and inner.attr in (
                "read_text",
                "read_bytes",
                "read",
            ):
                return True
    return False


def _contains_call(node: ast.AST) -> bool:
    return any(isinstance(child, ast.Call) for child in ast.walk(node))


def classify(module: PyModule, expr: ast.AST) -> str:
    """Bucket a boolean expression used in an assertion."""
    if isinstance(expr, ast.Constant):
        return "trivial" if bool(expr.value) else "content"
    if isinstance(expr, (ast.Tuple, ast.List, ast.Set)) and expr.elts:
        return "trivial"
    if isinstance(expr, ast.Dict) and expr.keys:
        return "trivial"
    if isinstance(expr, ast.BoolOp):
        categories = [classify(module, value) for value in expr.values]
        if isinstance(expr.op, ast.Or) and "trivial" in categories:
            return "trivial"
        meaningful = [c for c in categories if c != "trivial"]
        if not meaningful:
            return "trivial"
        if "content" in meaningful:
            return "content"
        return "exit" if "exit" in meaningful else "existence"
    if isinstance(expr, ast.UnaryOp) and isinstance(expr.op, ast.Not):
        inner = classify(module, expr.operand)
        return "content" if inner == "trivial" else inner
    if isinstance(expr, ast.Compare):
        if (
            len(expr.ops) == 1
            and isinstance(expr.ops[0], (ast.Eq, ast.Is, ast.LtE, ast.GtE))
            and ast.dump(expr.left) == ast.dump(expr.comparators[0])
            and not _contains_call(expr.left)
        ):
            return "trivial"
        sides = [expr.left, *expr.comparators]
        if any(_mentions_exit(side) for side in sides):
            return "exit"
        if any(_is_size_check(module, side) for side in sides) and all(
            _is_size_check(module, side) or _is_numeric_constant(side) for side in sides
        ):
            return "existence"
        return "content"
    if isinstance(expr, ast.Call):
        name = module.call_name(expr)
        if name in EXISTENCE_CALLS or name in SIZE_CALLS:
            return "existence"
        if isinstance(expr.func, ast.Attribute) and expr.func.attr in EXISTENCE_METHODS:
            return "existence"
    return "content"


def _unittest_category(module: PyModule, call: ast.Call) -> str | None:
    func = call.func
    if not (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id == "self"
        and func.attr.startswith("assert")
    ):
        return None
    attr = func.attr
    if attr in UNITTEST_RAISES:
        return None
    if attr in ("assertTrue", "assertFalse") and call.args:
        category = classify(module, call.args[0])
        return "content" if attr == "assertFalse" and category == "trivial" else category
    if attr in ("assertEqual", "assertIs", "assertGreaterEqual", "assertLessEqual") and (
        len(call.args) >= 2
    ):
        synthetic = ast.Compare(left=call.args[0], ops=[ast.Eq()], comparators=[call.args[1]])
        return classify(module, synthetic)
    return "content"


def swallows(
    module: PyModule, func: ast.AST, helpers: frozenset[str] | set[str] = frozenset()
) -> list[Swallow]:
    """Broad handlers that hide a check's failure, and ``suppress`` blocks.

    Only blocks whose body contains a check (an assertion, a unittest assert,
    ``pytest.fail``/``raises`` or a call to a checking helper) count: a broad
    ``except`` around plain parsing or cleanup code hides no check.
    """
    found: list[Swallow] = []
    for node in ast.walk(func):
        if isinstance(node, ast.Try):
            if not _contains_check(module, node.body, helpers):
                continue
            for handler in node.handlers:
                caught = _caught_names(handler.type)
                broad = caught is None or bool(caught & BROAD_EXCEPTIONS)
                if broad and not _handler_fails(module, handler):
                    label = "bare except" if caught is None else f"except {_fmt(caught)}"
                    found.append(Swallow(handler, label, node.body))
        elif isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                expr = item.context_expr
                if isinstance(expr, ast.Call) and module.call_name(expr) in (
                    "contextlib.suppress",
                    "suppress",
                ):
                    names = {(module.canonical(arg) or "").rsplit(".", 1)[-1] for arg in expr.args}
                    if names & BROAD_EXCEPTIONS and _contains_check(module, node.body, helpers):
                        found.append(Swallow(node, f"suppress({_fmt(names)})", node.body))
    return found


def _is_helper_call(call: ast.Call, helpers: frozenset[str] | set[str]) -> bool:
    """``helper(...)`` or ``self.helper(...)`` / ``cls.helper(...)`` for a checking helper."""
    func = call.func
    if isinstance(func, ast.Name):
        return func.id in helpers
    return (
        isinstance(func, ast.Attribute)
        and isinstance(func.value, ast.Name)
        and func.value.id in ("self", "cls")
        and func.attr in helpers
    )


def _contains_check(
    module: PyModule, body: Sequence[ast.stmt], helpers: frozenset[str] | set[str]
) -> bool:
    for stmt in body:
        for node in ast.walk(stmt):
            if isinstance(node, ast.Assert):
                return True
            if isinstance(node, ast.Call) and (
                _unittest_category(module, node) is not None
                or module.call_name(node) in RAISES_CALLS
                or (isinstance(node.func, ast.Attribute) and node.func.attr in UNITTEST_RAISES)
                or _is_helper_call(node, helpers)
            ):
                return True
    return False


def _fmt(names: Iterable[str]) -> str:
    return ", ".join(sorted(names))


def _caught_names(node: ast.AST | None) -> set[str] | None:
    if node is None:
        return None
    elements = node.elts if isinstance(node, ast.Tuple) else [node]
    names: set[str] = set()
    for element in elements:
        if isinstance(element, ast.Name):
            names.add(element.id)
        elif isinstance(element, ast.Attribute):
            names.add(element.attr)
    return names


_FAILURE_SINKS = frozenset({"append", "add", "extend", "insert", "update", "put", "put_nowait"})
_FAILURE_WORDS = ("fail", "error", "problem", "issue", "violation", "mismatch", "bad")


def _is_failing_constant(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Constant) and (
        node.value is False
        or (
            (isinstance(node.value, (int, float)) and not isinstance(node.value, bool))
            and node.value == 0
        )
    )


def _is_failing_verdict(node: ast.AST | None) -> bool:
    """``False``, ``0``, or a dict/tuple/list/call that carries one at the top level,
    such as ``{"score": False, "reasoning": ...}``, ``(False, msg)`` or ``Score(0)``."""
    if node is None:
        return False
    if _is_failing_constant(node):
        return True
    if isinstance(node, ast.Dict):
        return any(_is_failing_constant(value) for value in node.values)
    if isinstance(node, (ast.Tuple, ast.List)):
        return bool(node.elts) and _is_failing_constant(node.elts[0])
    if isinstance(node, ast.Call):
        return any(_is_failing_constant(arg) for arg in node.args) or any(
            _is_failing_constant(kw.value) for kw in node.keywords
        )
    return False


def _mentions(node: ast.AST, name: str | None) -> bool:
    return name is not None and any(
        isinstance(child, ast.Name) and child.id == name for child in ast.walk(node)
    )


def _names_failure(node: ast.AST) -> bool:
    text = (node.id if isinstance(node, ast.Name) else getattr(node, "attr", "")).lower()
    return any(word in text for word in _FAILURE_WORDS)


def _handler_fails(module: PyModule, handler: ast.ExceptHandler) -> bool:
    """Does the handler let the grader see the failure?"""
    exc = handler.name
    for stmt in handler.body:
        for node in ast.walk(stmt):
            if isinstance(node, (ast.Raise, ast.Assert)):
                return True
            if isinstance(node, ast.Return) and (
                _is_failing_verdict(node.value)
                or (node.value is not None and _mentions(node.value, exc))
            ):
                return True  # the failure becomes the function's verdict
            if isinstance(node, ast.Assign) and (
                _is_failing_constant(node.value)
                or _mentions(node.value, exc)
                or any(_names_failure(target) for target in node.targets)
            ):
                return True
            if isinstance(node, ast.AugAssign) and _names_failure(node.target):
                return True
            if isinstance(node, ast.Call):
                name = module.call_name(node) or ""
                if name in ("pytest.fail", "sys.exit", "self.fail", "os._exit"):
                    return True
                func = node.func
                if (
                    isinstance(func, ast.Attribute)
                    and func.attr in _FAILURE_SINKS
                    and (_names_failure(func.value) or any(_mentions(a, exc) for a in node.args))
                ):
                    return True
                if any(
                    isinstance(arg, (ast.Dict, ast.Tuple, ast.List)) and _is_failing_verdict(arg)
                    for arg in node.args
                ):
                    return True  # reports {"ok": False, ...} to the caller or harness
    return False


def _node_ids(statements: Iterable[ast.stmt]) -> set[int]:
    return {id(node) for stmt in statements for node in ast.walk(stmt)}


def _conditional_assertion_raise(node: ast.AST) -> bool:
    """``if not ok: raise AssertionError(...)``: a hand-written assertion."""
    if not isinstance(node, ast.If):
        return False
    for child in ast.walk(node):
        if isinstance(child, ast.Raise) and child.exc is not None:
            exc = child.exc.func if isinstance(child.exc, ast.Call) else child.exc
            name = exc.attr if isinstance(exc, ast.Attribute) else getattr(exc, "id", "")
            if name in ("AssertionError", "Failed") or name.endswith("Failure"):
                return True
    return False


def checking_helpers(modules: Sequence[PyModule]) -> set[str]:
    """Names of helper functions and methods that contain assertions (transitively).

    An assertion is an ``assert``, a unittest assert, ``pytest.fail``/``raises``, a
    conditional ``raise AssertionError(...)`` or a call to another checking helper.
    Calls count both as ``helper(...)`` and as ``self.helper(...)``."""
    functions: dict[str, tuple[PyModule, FunctionNode]] = {}
    for module in modules:
        for name, node in module.functions.items():
            if not name.startswith("test"):
                functions.setdefault(name, (module, node))
    helpers: set[str] = set()
    changed = True
    while changed:
        changed = False
        for name, (module, node) in functions.items():
            if name in helpers:
                continue
            for child in ast.walk(node):
                is_check = (
                    isinstance(child, ast.Assert) or _conditional_assertion_raise(child)
                ) or (
                    isinstance(child, ast.Call)
                    and (
                        _unittest_category(module, child) is not None
                        or module.call_name(child) in RAISES_CALLS
                        or _is_helper_call(child, helpers)
                    )
                )
                if is_check:
                    helpers.add(name)
                    changed = True
                    break
    return helpers


def decorator_names(module: PyModule, func: TestFunc) -> list[tuple[str, ast.AST]]:
    names: list[tuple[str, ast.AST]] = []
    targets: list[ast.expr] = list(func.node.decorator_list)
    if func.class_name and module.tree is not None:
        for stmt in module.tree.body:
            if isinstance(stmt, ast.ClassDef) and stmt.name == func.class_name:
                targets.extend(stmt.decorator_list)
    for decorator in targets:
        expr = decorator.func if isinstance(decorator, ast.Call) else decorator
        name = module.canonical(expr)
        if name:
            names.append((name, decorator))
    return names


def module_skip_marker(module: PyModule) -> ast.AST | None:
    """The module-level ``pytestmark`` assignment if it skips or xfails every test."""
    target = module.assignments.get("pytestmark")
    if target is None:
        return None
    for node in ast.walk(target):
        expr = node.func if isinstance(node, ast.Call) else node
        if isinstance(expr, ast.Attribute) and module.canonical(expr) in SKIP_MARKERS:
            return target
    return None


def summarize(module: PyModule, func: TestFunc, helpers: set[str]) -> TestSummary:
    summary = TestSummary(module=module, func=func)
    neutral: set[int] = set()
    for swallow in swallows(module, func.node, helpers):
        neutral |= _node_ids(swallow.body)

    for name, _ in decorator_names(module, func):
        if name in UNCONDITIONAL_SKIPS:
            summary.skipped = True
    if module_skip_marker(module) is not None:
        summary.skipped = True
    for stmt in func.node.body:
        if (
            isinstance(stmt, ast.Expr)
            and isinstance(stmt.value, ast.Call)
            and module.call_name(stmt.value) in ("pytest.skip", "pytest.xfail")
        ):
            summary.skipped = True

    for node in ast.walk(func.node):
        if isinstance(node, ast.Assert):
            summary.asserts.append(
                AssertInfo(node, classify(module, node.test), id(node) in neutral)
            )
        elif isinstance(node, ast.Call):
            name = module.call_name(node)
            category = _unittest_category(module, node)
            if category is not None:
                summary.asserts.append(AssertInfo(node, category, id(node) in neutral))
            elif name in RAISES_CALLS or (
                isinstance(node.func, ast.Attribute) and node.func.attr in UNITTEST_RAISES
            ):
                summary.raises = True
            elif _is_helper_call(node, helpers):
                summary.helper_checks = True
            elif name in ("subprocess.check_call", "subprocess.check_output") or (
                name == "subprocess.run"
                and any(
                    kw.arg == "check"
                    and isinstance(kw.value, ast.Constant)
                    and kw.value.value is True
                    for kw in node.keywords
                )
            ):
                summary.exit_via_check = True
    return summary
