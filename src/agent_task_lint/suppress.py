"""Inline suppressions.

* ``# atl: ignore[ATL401]`` on the reported line, or alone on the line above it
  (needed for Dockerfiles, where trailing comments are not allowed).
* ``# atl: ignore`` without codes suppresses every rule on that line.
* ``# atl: ignore-file[ATL308]`` anywhere in a file suppresses those rules for the file.
* In Markdown, use ``<!-- atl: ignore[ATL107] -->``.

Codes may be prefixes: ``ATL4`` silences the whole unstated-requirements family.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from agent_task_lint.analysis.files import read_text

_DIRECTIVE = re.compile(r"atl:\s*(ignore-file|ignore)(?:\[([A-Za-z0-9,\s]*)\])?")
_COMMENT_ONLY = re.compile(r"^\s*(#|//|<!--|--|;)")
ALL = "*"


@dataclass
class FileSuppressions:
    lines: dict[int, set[str]] = field(default_factory=dict)
    whole_file: set[str] = field(default_factory=set)

    @staticmethod
    def _matches(codes: set[str], rule_id: str) -> bool:
        return ALL in codes or any(rule_id.startswith(code) for code in codes)

    def suppresses(self, rule_id: str, line: int | None) -> bool:
        if self._matches(self.whole_file, rule_id):
            return True
        return line is not None and self._matches(self.lines.get(line, set()), rule_id)


def parse_suppressions(text: str) -> FileSuppressions:
    result = FileSuppressions()
    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        for match in _DIRECTIVE.finditer(line):
            kind, raw = match.group(1), match.group(2)
            codes = {c.strip().upper() for c in raw.split(",") if c.strip()} if raw else {ALL}
            if kind == "ignore-file":
                result.whole_file |= codes
                continue
            result.lines.setdefault(number, set()).update(codes)
            if _COMMENT_ONLY.match(line):
                result.lines.setdefault(number + 1, set()).update(codes)
    return result


class SuppressionIndex:
    """Caches parsed suppressions per file."""

    def __init__(self) -> None:
        self._cache: dict[Path, FileSuppressions] = {}

    def for_file(self, path: Path) -> FileSuppressions:
        if path not in self._cache:
            text = read_text(path) if path.is_file() else None
            self._cache[path] = parse_suppressions(text or "")
        return self._cache[path]

    def suppressed(self, rule_id: str, path: Path | None, line: int | None) -> bool:
        if path is None:
            return False
        return self.for_file(path).suppresses(rule_id, line)
