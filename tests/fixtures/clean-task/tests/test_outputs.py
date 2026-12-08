"""Hidden grader tests for the clean-task fixture."""

import json
import os
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
OUTPUT = WORKDIR / "level_counts.json"
EXPECTED = {"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}


def load_output() -> dict:
    return json.loads(OUTPUT.read_text())


def test_output_is_a_json_object() -> None:
    assert isinstance(load_output(), dict)


def test_every_level_is_reported() -> None:
    assert set(load_output()) == set(EXPECTED)


def test_counts_match_the_log() -> None:
    assert load_output() == EXPECTED
