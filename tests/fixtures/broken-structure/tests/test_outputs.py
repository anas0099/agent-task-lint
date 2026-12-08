"""Hidden grader tests for the broken-structure fixture: helpers only, no tests."""

import json
from pathlib import Path


def load_config(path: Path) -> dict:
    return json.loads(path.read_text())
