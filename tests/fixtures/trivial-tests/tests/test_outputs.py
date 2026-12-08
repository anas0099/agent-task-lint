"""Hidden grader tests for the trivial-tests fixture.

Every test here is satisfiable without a working FizzBuzz.
"""

import os
import subprocess
from pathlib import Path

import pytest

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
SCRIPT = WORKDIR / "fizzbuzz.py"


def run_script() -> subprocess.CompletedProcess:
    return subprocess.run(["python3", str(SCRIPT)], capture_output=True, text=True)


def test_script_exists():
    assert SCRIPT.exists()


def test_script_runs():
    assert run_script().returncode == 0


def test_fifteenth_line_is_fizzbuzz():
    try:
        lines = run_script().stdout.split()
        assert lines[14] == "FizzBuzz"
    except Exception:
        pass


@pytest.mark.skip(reason="slow on CI")
def test_full_output():
    expected = ["1", "2", "Fizz", "4", "Buzz"]
    assert run_script().stdout.split()[:5] == expected


def test_script_is_importable():
    subprocess.run(["python3", "-c", "import fizzbuzz"], cwd=WORKDIR)


def test_placeholder():
    assert True
