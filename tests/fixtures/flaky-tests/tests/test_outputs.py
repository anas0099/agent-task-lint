"""Hidden grader tests for the flaky-tests fixture.

The second test leaks state through a shared temporary directory, a common
source of real flakiness. It fails on every second run in the same state
directory, so `atl verify --repeat 3` reports the flake (ATL603) reliably.
"""

import json
import os
import tempfile
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
OUTPUT = WORKDIR / "level_counts.json"
EXPECTED = {"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}
STATE_DIR = Path(os.environ.get("ATL_FIXTURE_STATE", tempfile.gettempdir()))
RUN_COUNTER = STATE_DIR / "atl-flaky-fixture.txt"  # atl: ignore[ATL402]


def next_run_number() -> int:
    previous = int(RUN_COUNTER.read_text()) if RUN_COUNTER.exists() else 0
    RUN_COUNTER.write_text(str(previous + 1))
    return previous + 1


def test_counts_match_the_log() -> None:
    assert json.loads(OUTPUT.read_text()) == EXPECTED


def test_cached_result_is_fresh() -> None:
    # Stands in for a cache that goes stale between runs.
    stale = next_run_number() % 2 == 0
    assert not stale
