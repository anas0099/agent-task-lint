"""File helpers: safe text reads, directory walks and content similarity."""

from __future__ import annotations

import difflib
import hashlib
import re
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

MAX_TEXT_BYTES = 1_000_000
MAX_COMPARE_BYTES = 200_000
SKIP_DIRS = frozenset({".git", "__pycache__", "node_modules", ".venv", ".mypy_cache"})


def read_text(path: Path, limit: int = MAX_TEXT_BYTES) -> str | None:
    """Return the file as text, or None for binary, oversized or unreadable files."""
    try:
        if path.stat().st_size > limit:
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    return data.decode("utf-8", errors="replace")


def read_sqlite_schema(path: Path) -> str | None:
    """Return the CREATE statements of a SQLite database, or None if it is not one.

    An agent that is handed a database can list its tables and columns, so the
    schema counts as text it can read. Rows are not read. The file is opened
    read-only and immutable, so no journal is written next to it.
    """
    try:
        with path.open("rb") as handle:
            if handle.read(16) != b"SQLite format 3\0":
                return None
        uri = f"{path.resolve().as_uri()}?mode=ro&immutable=1"
        conn = sqlite3.connect(uri, uri=True)
        try:
            rows = conn.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL").fetchall()
        finally:
            conn.close()
    except (OSError, sqlite3.Error):
        return None
    return "\n".join(row[0] for row in rows)


def walk_files(root: Path) -> Iterator[Path]:
    """Yield regular files under ``root`` in sorted order, skipping VCS and cache dirs."""
    if not root.is_dir():
        return
    for path in sorted(root.iterdir()):
        if path.is_symlink():
            continue
        if path.is_dir():
            if path.name in SKIP_DIRS:
                continue
            yield from walk_files(path)
        elif path.is_file():
            yield path


@dataclass
class TextFile:
    """A text file with its path relative to some base directory."""

    path: Path
    rel: str
    text: str

    @cached_property
    def lines(self) -> list[str]:
        return self.text.splitlines()

    def line_matching(self, pattern: re.Pattern[str]) -> int | None:
        for number, line in enumerate(self.lines, start=1):
            if pattern.search(line):
                return number
        return None


def sha256_file(path: Path) -> str | None:
    try:
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return None


def _meaningful(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


_LONG_LINE = 200
_LONG_LINE_SPLIT = re.compile(r"(?<=[,;{}\[\]>])")


def _units(text: str) -> list[str]:
    """Split text into whitespace-normalized, non-empty lines for comparison.

    Lines longer than ``_LONG_LINE`` (minified JSON, JS or HTML) are split after
    common delimiters, so one huge line does not count as a single unit.
    """
    units: list[str] = []
    for raw in text.splitlines():
        line = " ".join(raw.split())
        if not line:
            continue
        if len(line) > _LONG_LINE:
            units.extend(part.strip() for part in _LONG_LINE_SPLIT.split(line) if part.strip())
        else:
            units.append(line)
    return units


def similarity(a: str, b: str) -> float:
    """Similarity ratio in [0, 1] between two texts, ignoring whitespace differences.

    Texts are compared line by line (after normalizing whitespace inside each line
    and dropping blank lines), like a diff. Comparing characters instead is
    quadratic in file size and made large tasks take minutes.

    Very small texts are ignored (ratio 0) because short files such as an empty
    ``__init__.py`` match each other trivially.
    """
    left, right = _meaningful(a), _meaningful(b)
    if len(left) < 40 or len(right) < 40:
        return 0.0
    if left == right:
        return 1.0
    if len(left) > MAX_COMPARE_BYTES or len(right) > MAX_COMPARE_BYTES:
        return 0.0
    matcher = difflib.SequenceMatcher(None, _units(a), _units(b), autojunk=False)
    if matcher.real_quick_ratio() < 0.5 or matcher.quick_ratio() < 0.5:
        return 0.0
    return matcher.ratio()
