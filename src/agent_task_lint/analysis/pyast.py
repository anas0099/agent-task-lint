"""Python AST helpers for grader test files.

The central piece is a tiny constant resolver. Grader tests rarely write a path
as one literal; they build it from pieces such as
``Path(os.environ.get("ATL_WORKDIR", "/app")) / "out.json"``. The resolver folds
those expressions back into ``"/app/out.json"`` so rules can reason about the
paths, strings and numbers a grader actually checks.
"""

from __future__ import annotations

import ast
import posixpath
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path

Value = str | int | float
FunctionNode = ast.FunctionDef | ast.AsyncFunctionDef

PATH_CONSTRUCTORS = frozenset(
    {
        "pathlib.Path",
        "pathlib.PurePath",
        "pathlib.PosixPath",
        "pathlib.PurePosixPath",
        "os.path.join",
        "posixpath.join",
    }
)
ENV_GETTERS = frozenset({"os.environ.get", "os.getenv", "os.environ.setdefault"})
REGEX_FUNCS = frozenset(
    {"re.match", "re.fullmatch", "re.search", "re.compile", "re.findall", "re.finditer"}
)
EXISTENCE_CALLS = frozenset(
    {
        "os.path.exists",
        "os.path.isfile",
        "os.path.isdir",
        "os.path.lexists",
        "os.path.islink",
        "os.access",
    }
)
EXISTENCE_METHODS = frozenset({"exists", "is_file", "is_dir", "is_symlink"})
SIZE_CALLS = frozenset({"os.path.getsize"})
EXIT_ATTRS = frozenset({"returncode", "exit_code", "exitcode", "exitstatus", "status_code"})


@dataclass
class TestFunc:
    """A collected test function or method."""

    __test__ = False  # not a pytest test class

    node: FunctionNode
    name: str
    class_name: str | None = None

    @property
    def qualname(self) -> str:
        return f"{self.class_name}.{self.name}" if self.class_name else self.name


@dataclass
class PyModule:
    """A parsed Python file from the tests directory."""

    path: Path
    source: str
    tree: ast.Module | None
    syntax_error: SyntaxError | None
    is_test_file: bool
    aliases: dict[str, str] = field(default_factory=dict)
    assignments: dict[str, ast.expr] = field(default_factory=dict)
    functions: dict[str, FunctionNode] = field(default_factory=dict)

    @classmethod
    def parse(cls, path: Path, source: str, is_test_file: bool) -> PyModule:
        try:
            tree = ast.parse(source, filename=str(path))
        except SyntaxError as exc:
            return cls(path, source, None, exc, is_test_file)
        module = cls(path, source, tree, None, is_test_file)
        module._index()
        return module

    def _index(self) -> None:
        assert self.tree is not None
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.asname:
                        self.aliases[alias.asname] = alias.name
                    else:
                        top = alias.name.split(".")[0]
                        self.aliases.setdefault(top, top)
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                for alias in node.names:
                    self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"
        for stmt in self.tree.body:
            self._record_assignment(stmt, self.assignments)
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                self.functions[stmt.name] = stmt
            elif isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self.functions.setdefault(item.name, item)

    @staticmethod
    def _record_assignment(stmt: ast.stmt, env: dict[str, ast.expr]) -> None:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
            target = stmt.targets[0]
            if isinstance(target, ast.Name):
                env[target.id] = stmt.value
        elif (
            isinstance(stmt, ast.AnnAssign)
            and isinstance(stmt.target, ast.Name)
            and stmt.value is not None
        ):
            env[stmt.target.id] = stmt.value

    # Names -----------------------------------------------------------------

    def canonical(self, node: ast.AST) -> str | None:
        """Dotted name of an expression with import aliases expanded."""
        parts: list[str] = []
        current = node
        while isinstance(current, ast.Attribute):
            parts.append(current.attr)
            current = current.value
        if not isinstance(current, ast.Name):
            return None
        head = self.aliases.get(current.id, current.id)
        parts.append(head)
        return ".".join(reversed(parts))

    def call_name(self, call: ast.Call) -> str | None:
        return self.canonical(call.func)

    # Collection ------------------------------------------------------------

    def tests(self) -> list[TestFunc]:
        if self.tree is None or not self.is_test_file:
            return []
        found: list[TestFunc] = []
        for stmt in self.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)) and stmt.name.startswith(
                "test"
            ):
                found.append(TestFunc(stmt, stmt.name))
            elif isinstance(stmt, ast.ClassDef) and _is_test_class(stmt):
                for item in stmt.body:
                    if isinstance(
                        item, (ast.FunctionDef, ast.AsyncFunctionDef)
                    ) and item.name.startswith("test"):
                        found.append(TestFunc(item, item.name, stmt.name))
        return found

    def collects_tests(self) -> bool:
        """Whether pytest would collect at least one test from this module.

        Unlike :meth:`tests`, this also counts test methods a ``Test*`` class
        inherits from a base class defined in the same module, which pytest
        collects on the subclass.
        """
        if self.tests():
            return True
        if self.tree is None or not self.is_test_file:
            return False
        classes = {s.name: s for s in self.tree.body if isinstance(s, ast.ClassDef)}

        def has_test_method(node: ast.ClassDef, seen: set[str]) -> bool:
            if node.name in seen:
                return False
            seen.add(node.name)
            for item in node.body:
                if isinstance(
                    item, (ast.FunctionDef, ast.AsyncFunctionDef)
                ) and item.name.startswith("test"):
                    return True
            return any(
                isinstance(base, ast.Name)
                and base.id in classes
                and has_test_method(classes[base.id], seen)
                for base in node.bases
            )

        return any(_is_test_class(c) and has_test_method(c, set()) for c in classes.values())

    @property
    def imported_modules(self) -> set[str]:
        """Top-level names of the modules this module imports, relative imports included."""
        names: set[str] = set()
        if self.tree is None:
            return names
        for node in ast.walk(self.tree):
            if isinstance(node, ast.Import):
                names.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                if node.module:
                    names.add(node.module.split(".")[0])
                elif node.level:  # from . import helpers
                    names.update(alias.name for alias in node.names)
        return names

    def env_for(self, func: FunctionNode | None) -> dict[str, ast.expr]:
        """Name bindings visible in ``func``: module assignments plus local ones."""
        env = dict(self.assignments)
        if func is None:
            return env
        for stmt in ast.walk(func):
            if isinstance(stmt, (ast.Assign, ast.AnnAssign)):
                self._record_assignment(stmt, env)
        return env

    # Resolution ------------------------------------------------------------

    def resolve(
        self, node: ast.AST | None, env: Mapping[str, ast.expr], depth: int = 0
    ) -> Value | None:
        """Fold ``node`` into a str, int or float constant when it is statically known."""
        if node is None or depth > 25:
            return None
        if isinstance(node, ast.Constant):
            value = node.value
            if isinstance(value, bool) or not isinstance(value, (str, int, float)):
                return None
            return value
        if isinstance(node, ast.Name):
            target = env.get(node.id)
            return self.resolve(target, env, depth + 1) if target is not None else None
        if isinstance(node, ast.JoinedStr):
            pieces: list[str] = []
            for part in node.values:
                if isinstance(part, ast.Constant):
                    pieces.append(str(part.value))
                elif isinstance(part, ast.FormattedValue) and part.format_spec is None:
                    inner = self.resolve(part.value, env, depth + 1)
                    if inner is None:
                        return None
                    pieces.append(str(inner))
                else:
                    return None
            return "".join(pieces)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.USub, ast.UAdd)):
            inner = self.resolve(node.operand, env, depth + 1)
            if isinstance(inner, (int, float)):
                return -inner if isinstance(node.op, ast.USub) else inner
            return None
        if isinstance(node, ast.BinOp):
            return self._resolve_binop(node, env, depth)
        if isinstance(node, ast.Call):
            return self._resolve_call(node, env, depth)
        return None

    def _resolve_binop(
        self, node: ast.BinOp, env: Mapping[str, ast.expr], depth: int
    ) -> Value | None:
        left = self.resolve(node.left, env, depth + 1)
        right = self.resolve(node.right, env, depth + 1)
        if left is None or right is None:
            return None
        if isinstance(left, str) and isinstance(right, str):
            if isinstance(node.op, ast.Div):
                return posixpath.join(left, right)
            if isinstance(node.op, ast.Add):
                return left + right
            return None
        if isinstance(left, str) or isinstance(right, str):
            return None
        try:
            if isinstance(node.op, ast.Add):
                return left + right
            if isinstance(node.op, ast.Sub):
                return left - right
            if isinstance(node.op, ast.Mult):
                return left * right
            if isinstance(node.op, ast.Div):
                return left / right
            if isinstance(node.op, ast.Pow) and abs(right) <= 64:
                return left**right
        except (ZeroDivisionError, OverflowError):
            return None
        return None

    def _resolve_call(
        self, node: ast.Call, env: Mapping[str, ast.expr], depth: int
    ) -> Value | None:
        name = self.call_name(node)
        if name in PATH_CONSTRUCTORS:
            parts = [self.resolve(arg, env, depth + 1) for arg in node.args]
            if not parts or not all(isinstance(part, str) for part in parts):
                return None
            return posixpath.join(*parts)  # type: ignore[arg-type]
        if name in ENV_GETTERS and len(node.args) >= 2:
            return self.resolve(node.args[1], env, depth + 1)
        if name in ("str", "os.fspath") and len(node.args) == 1:
            inner = self.resolve(node.args[0], env, depth + 1)
            return inner if isinstance(inner, str) else None
        if isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            if attr in ("resolve", "absolute", "expanduser") and not node.args:
                return self.resolve(node.func.value, env, depth + 1)
            if attr == "joinpath":
                base = self.resolve(node.func.value, env, depth + 1)
                parts = [self.resolve(arg, env, depth + 1) for arg in node.args]
                if isinstance(base, str) and all(isinstance(part, str) for part in parts):
                    return posixpath.join(base, *parts)  # type: ignore[arg-type]
        return None

    # Traversal -------------------------------------------------------------

    def scopes(self) -> Iterator[tuple[FunctionNode | None, ast.AST]]:
        """Yield (enclosing function or None, statement) for every top-level statement
        and every statement inside module-level functions and class methods."""
        if self.tree is None:
            return
        for stmt in self.tree.body:
            if isinstance(stmt, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield stmt, stmt
            elif isinstance(stmt, ast.ClassDef):
                for item in stmt.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        yield item, item
                    else:
                        yield None, item
            else:
                yield None, stmt


def _is_test_class(node: ast.ClassDef) -> bool:
    if node.name.startswith("Test"):
        return True
    for base in node.bases:
        name = base.attr if isinstance(base, ast.Attribute) else getattr(base, "id", "")
        if name.endswith("TestCase"):
            return True
    return False


def is_docstring(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Expr)
        and isinstance(node.value, ast.Constant)
        and isinstance(node.value.value, str)
    )


def significant_digits(value: int | float) -> int:
    """Number of significant digits, used to tell precise answers from round constants."""
    text = repr(abs(value)).lower()
    if "e" in text:
        text = text.split("e")[0]
    digits = text.replace(".", "").lstrip("0")
    if isinstance(value, int) or "." not in text:
        digits = digits.rstrip("0")
    return len(digits)
