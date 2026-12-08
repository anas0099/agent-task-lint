"""Hidden grader tests for the unstated-literal fixture.

The oracle passes, but these tests check names, paths and formats that
instruction.md never mentions, so an agent that follows the instruction fails.
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
REPORT = WORKDIR / "output" / "word_counts.json"
SCRIPT = WORKDIR / "wordcount.py"


def load_report() -> dict:
    return json.loads(REPORT.read_text())


def test_per_line_counts() -> None:
    assert load_report()["per_line"] == [5, 3, 7]


def test_mean_is_rounded() -> None:
    assert load_report()["mean_words"] == round(15 / 3, 2)


def test_generated_at_timestamp() -> None:
    stamp = load_report()["generated_at"]
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", stamp)


def test_json_flag_prints_the_report() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--json"], capture_output=True, text=True, check=True
    )
    assert json.loads(result.stdout)["per_line"] == [5, 3, 7]


def test_count_words_function() -> None:
    sys.path.insert(0, str(WORKDIR))
    from wordcount import count_words

    assert count_words("one two three") == 3


def test_runs_quickly() -> None:
    start = time.perf_counter()
    subprocess.run([sys.executable, str(SCRIPT)], check=True, cwd=WORKDIR)
    assert time.perf_counter() - start < 0.5
