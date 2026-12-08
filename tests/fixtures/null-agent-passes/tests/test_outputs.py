"""Hidden grader tests for the null-agent-passes fixture.

The tests are fine. The environment is not: it already contains the fix, so a
null agent passes. Static rules cannot see that; `atl verify` can.
"""

import os
import subprocess
import sys
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
SCRIPT = WORKDIR / "stats.py"


def run_script() -> str:
    result = subprocess.run(
        [sys.executable, str(SCRIPT)], capture_output=True, text=True, cwd=WORKDIR, check=True
    )
    return result.stdout.strip()


def test_prints_the_median_of_an_even_count() -> None:
    assert float(run_script()) == 5.0
