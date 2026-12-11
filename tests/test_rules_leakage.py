"""ATL2xx leakage rules."""

from __future__ import annotations

import pytest

from agent_task_lint.config import Layout

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

SOLVE = read_fixture("clean-task/solution/solve.sh")
TESTS = read_fixture("clean-task/tests/test_outputs.py")
STATS_ORACLE = read_fixture("null-agent-passes/solution/solve.sh")
FIXED_STATS = STATS_ORACLE.split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0] + "\n"
DIGEST = "5e884898da28047151d0e56f8dc6292773603d0d6aabbdd62a11ef721d1542d8"
CHECKER = '''
"""Validate /app/level_counts.json. Run: python3 /app/check_counts.py"""
import json
import sys

LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR")


def check(path: str) -> list[str]:
    data = json.load(open(path))
    return [level for level in LEVELS if not isinstance(data.get(level), int)]


if __name__ == "__main__":
    problems = check("/app/level_counts.json")
    print("ok" if not problems else f"missing: {problems}")
    sys.exit(1 if problems else 0)
'''
PUBLIC_CHECKER_DOCKERFILE = """\
FROM python:3.12-slim-bookworm
WORKDIR /app
COPY logs/ /app/logs/
COPY check_counts.py /app/check_counts.py
"""
HASH_TEST = f'''
import hashlib
import os
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))


def test_digest_of_the_output() -> None:
    digest = hashlib.sha256((WORKDIR / "level_counts.json").read_bytes()).hexdigest()
    assert digest == "{DIGEST}"
'''
NUMBER_TEST = """
import json
import os
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))


def test_weighted_score() -> None:
    data = json.loads((WORKDIR / "level_counts.json").read_text())
    assert data["INFO"] * 1.5 == 48213.75
"""

CASES = [
    RuleCase(
        "ATL201",
        positive={"environment/Dockerfile": "FROM python:3.12-slim\nCOPY tests/ /tests/\n"},
        note="tests-dir",
    ),
    RuleCase(
        "ATL201",
        positive={"environment/Dockerfile": "FROM python:3.12-slim\nCOPY ../solution /opt/s\n"},
        note="solution-dir",
    ),
    RuleCase(
        "ATL201",
        positive={"environment/Dockerfile": "FROM python:3.12-slim\nCOPY . /app\n"},
        negative={
            "environment/Dockerfile": "FROM python:3.12-slim\nCOPY . /app\n",
            ".dockerignore": "tests/\nsolution/\n",
        },
        settings={"layout": Layout(docker_context=".")},
        note="root-context",
    ),
    RuleCase(
        "ATL202",
        positive={"environment/scripts/run.sh": SOLVE},
        note="oracle-copy",
    ),
    RuleCase(
        "ATL202",
        positive={"environment/backup/stats_fixed.py": FIXED_STATS},
        base="null-agent-passes",
        note="heredoc-output",
    ),
    RuleCase(
        "ATL202",
        positive={"environment/stats.py": FIXED_STATS},
        base="null-agent-passes",
        note="already-patched",
    ),
    RuleCase("ATL203", positive={"environment/visible_tests.py": TESTS}),
    RuleCase(
        "ATL203",
        # A checker swept in with the whole directory may be an accident...
        positive={
            "tests/verifier_check_counts.py": CHECKER,
            "environment/check_counts.py": CHECKER,
            "environment/Dockerfile": PUBLIC_CHECKER_DOCKERFILE.replace(
                "COPY check_counts.py /app/check_counts.py", "COPY . /app/"
            ),
        },
        # ...one the Dockerfile copies by name is shipped to the agent on purpose.
        negative={
            "tests/verifier_check_counts.py": CHECKER,
            "environment/check_counts.py": CHECKER,
            "environment/Dockerfile": PUBLIC_CHECKER_DOCKERFILE,
        },
        note="public-checker",
    ),
    RuleCase(
        "ATL203",
        # Shipping the hidden test suite itself by name still shows every assertion.
        positive={
            "environment/test_outputs.py": TESTS,
            "environment/Dockerfile": PUBLIC_CHECKER_DOCKERFILE.replace(
                "check_counts.py", "test_outputs.py"
            ),
        },
        note="shipped-test-suite",
    ),
    RuleCase(
        "ATL203",
        # Copying a file of answers by name is still a leak.
        positive={
            "tests/expected_counts.py": CHECKER,
            "environment/check_counts.py": CHECKER,
            "environment/Dockerfile": PUBLIC_CHECKER_DOCKERFILE,
        },
        note="public-checker-answers",
    ),
    RuleCase(
        "ATL204",
        positive={"tests/test_outputs.py": HASH_TEST, "environment/logs/notes.txt": DIGEST},
        negative={"tests/test_outputs.py": HASH_TEST},
        note="hash",
    ),
    RuleCase(
        "ATL204",
        positive={"tests/test_outputs.py": NUMBER_TEST, "environment/old.txt": "48213.75\n"},
        negative={"tests/test_outputs.py": NUMBER_TEST, "environment/old.txt": "148213.751\n"},
        note="number",
    ),
    RuleCase("ATL205", positive={"environment/.git/HEAD": "ref: refs/heads/main\n"}),
    RuleCase(
        "ATL206",
        positive={"environment/expected_output.json": '{"INFO": 6}\n'},
        negative={"environment/expectations.md": "notes\n"},
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_patched_file_at_same_path_is_not_a_leak(make_task) -> None:
    """An oracle that rewrites an environment file is expected to look similar to it."""
    root = make_task(base="null-agent-passes")
    assert not of_rule(lint(root), "ATL202")


def test_leaky_fixture_points_at_dockerfile_lines(make_task) -> None:
    root = make_task(base="leaky-dockerfile")
    lines = sorted(f.line for f in of_rule(lint(root), "ATL201"))
    assert lines == [6, 7]
