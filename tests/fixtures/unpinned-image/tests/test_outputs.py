"""Hidden grader tests for the unpinned-image fixture."""

import os
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))


def test_hello_file_content() -> None:
    assert (WORKDIR / "hello.txt").read_text() == "hello, world\n"
