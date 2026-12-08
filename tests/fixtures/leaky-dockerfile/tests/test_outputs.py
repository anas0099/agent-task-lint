"""Hidden grader tests for the leaky-dockerfile fixture."""

import os
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
CHECKSUM = WORKDIR / "checksum.txt"


def test_checksum_matches_payload() -> None:
    assert CHECKSUM.read_text().strip() == "7aa163eeb1941039feab40f8ef857c426ec915ff6a1d47c8c9843d6434011539"


def test_checksum_ends_with_newline() -> None:
    assert CHECKSUM.read_text().endswith("\n")
