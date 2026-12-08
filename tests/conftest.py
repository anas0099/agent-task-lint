from __future__ import annotations

import itertools
from pathlib import Path

import pytest

from helpers import Files, MakeTask, copy_fixture


@pytest.fixture
def make_task(tmp_path: Path) -> MakeTask:
    """Copy a fixture task into tmp_path and overwrite or delete some of its files."""
    counter = itertools.count(1)

    def _make(files: Files | None = None, base: str = "clean-task") -> Path:
        return copy_fixture(tmp_path / f"task{next(counter)}", base, files)

    return _make
