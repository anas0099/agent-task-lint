"""File helpers: safe text reads, directory walks and content similarity."""

from __future__ import annotations

import difflib
import hashlib
import re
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


def similarity(a: str, b: str) -> float:
    """Similarity ratio in [0, 1] between two texts, ignoring whitespace differences.

    Very small texts are ignored (ratio 0) because short files such as an empty
    ``__init__.py`` match each other trivially.
    """
    left, right = _meaningful(a), _meaningful(b)
    if len(left) < 40 or len(right) < 40:
        return 0.0
    if len(left) > MAX_COMPARE_BYTES or len(right) > MAX_COMPARE_BYTES:
        return 1.0 if left == right else 0.0
    matcher = difflib.SequenceMatcher(None, left, right, autojunk=False)
    if matcher.real_quick_ratio() < 0.5 or matcher.quick_ratio() < 0.5:
        return 0.0
    return matcher.ratio()
