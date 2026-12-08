"""ATL4xx unstated-requirement rules."""

from __future__ import annotations

import pytest

from agent_task_lint.config import Settings

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

INSTRUCTION = read_fixture("clean-task/instruction.md")
HEADER = """
import json
import os
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import pytest

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
OUTPUT = WORKDIR / "level_counts.json"


def load() -> dict:
    return json.loads(OUTPUT.read_text())
"""


def grader(body: str) -> str:
    return HEADER + body


def with_instruction(extra: str, body: str) -> dict[str, str]:
    return {
        "instruction.md": INSTRUCTION + "\n" + extra + "\n",
        "tests/test_outputs.py": grader(body),
    }


KEY_TEST = '\n\ndef test_total() -> None:\n    assert load()["total_lines"] == 11\n'
TEXT_TEST = '\n\ndef test_banner() -> None:\n    assert load()["banner"].startswith("Summary OK")\n'
PATH_TEST = (
    '\n\ndef test_report() -> None:\n    assert (WORKDIR / "out" / "summary.csv").exists()\n'
)
IMPORT_TEST = (
    "\n\ndef test_function() -> None:\n    from levels import count_levels\n\n"
    '    assert count_levels(["a INFO b"]) == {"INFO": 1}\n'
)
FLAG_TEST = (
    "\n\ndef test_cli() -> None:\n"
    '    proc = subprocess.run([sys.executable, "/app/levels.py", "--top", "2"],'
    " capture_output=True, text=True, check=True)\n"
    '    assert proc.stdout.splitlines() == ["INFO 6", "ERROR 3"]\n'
)
REGEX_TEST = (
    "\n\ndef test_stamp() -> None:\n"
    '    assert re.fullmatch(r"\\d{2}/\\d{2}/\\d{4}", load()["generated"])\n'
)
STRFTIME_TEST = (
    "\n\ndef test_date() -> None:\n"
    '    datetime.strptime(load()["generated"], "%d.%m.%Y")\n'
    '    assert load()["generated"]\n'
)
APPROX_TEST = (
    "\n\ndef test_ratio() -> None:\n"
    '    assert load()["error_ratio"] == pytest.approx(3 / 11, abs=0.001)\n'
)
EXIT_TEST = (
    "\n\ndef test_bad_input_exit_code() -> None:\n"
    '    proc = subprocess.run([sys.executable, "/app/levels.py", "missing.log"])\n'
    "    assert proc.returncode == 3\n"
)
TIMING_TEST = (
    "\nimport time\n\n\ndef test_fast() -> None:\n    started = time.monotonic()\n"
    '    subprocess.run([sys.executable, "/app/levels.py"], check=True)\n'
    "    elapsed = time.monotonic() - started\n    assert elapsed < 2.0\n"
)

CASES = [
    RuleCase(
        "ATL401",
        positive={"tests/test_outputs.py": grader(KEY_TEST)},
        negative=with_instruction("Also include a `total_lines` key.", KEY_TEST),
        note="key",
    ),
    RuleCase(
        "ATL401",
        positive={"tests/test_outputs.py": grader(TEXT_TEST)},
        negative=with_instruction('The `banner` value starts with "Summary OK".', TEXT_TEST),
        note="text",
    ),
    RuleCase(
        "ATL402",
        positive={"tests/test_outputs.py": grader(PATH_TEST)},
        negative=with_instruction("Also write `/app/out/summary.csv`.", PATH_TEST),
    ),
    RuleCase(
        "ATL403",
        positive={"tests/test_outputs.py": grader(IMPORT_TEST)},
        negative=with_instruction(
            "Put a function `count_levels(lines)` in `/app/levels.py`.", IMPORT_TEST
        ),
        note="import",
    ),
    RuleCase(
        "ATL403",
        positive={"tests/test_outputs.py": grader(FLAG_TEST)},
        negative=with_instruction(
            "`/app/levels.py --top N` prints the N most common levels as `LEVEL COUNT` lines.",
            FLAG_TEST,
        ),
        note="flag",
    ),
    RuleCase(
        "ATL404",
        positive={"tests/test_outputs.py": grader(REGEX_TEST)},
        negative=with_instruction("Write `generated` as a date such as `03/01/2026`.", REGEX_TEST),
        note="regex",
    ),
    RuleCase(
        "ATL404",
        positive={"tests/test_outputs.py": grader(STRFTIME_TEST)},
        negative=with_instruction("Write `generated` as DD.MM.YYYY.", STRFTIME_TEST),
        note="strftime",
    ),
    RuleCase(
        "ATL405",
        positive={"tests/test_outputs.py": grader(APPROX_TEST)},
        negative=with_instruction("Add `error_ratio`, accurate to within 0.001.", APPROX_TEST),
        note="tolerance",
    ),
    RuleCase(
        "ATL405",
        positive={"tests/test_outputs.py": grader(EXIT_TEST)},
        negative=with_instruction("A missing log file must exit with status 3.", EXIT_TEST),
        note="exit-code",
    ),
    RuleCase(
        "ATL405",
        positive={"tests/test_outputs.py": grader(TIMING_TEST)},
        negative=with_instruction("The script must finish within 2 seconds.", TIMING_TEST),
        note="time-limit",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_values_visible_in_environment_count_as_stated(make_task) -> None:
    root = make_task({"tests/test_outputs.py": grader(KEY_TEST)})
    (root / "environment" / "schema.json").write_text('{"total_lines": "int"}\n')
    assert not of_rule(lint(root), "ATL401")
    strict = Settings(search_environment=False)
    assert of_rule(lint(root, strict), "ATL401")


def test_function_inputs_are_not_requirements(make_task) -> None:
    body = (
        "\n\ndef expected_for(text: str) -> dict:\n    return {}\n\n\n"
        'def test_parse() -> None:\n    assert load() == expected_for("some free text input")\n'
    )
    root = make_task({"tests/test_outputs.py": grader(body)})
    assert not of_rule(lint(root), "ATL401")


def test_hashes_are_left_to_the_leakage_rules(make_task) -> None:
    body = '\n\ndef test_digest() -> None:\n    assert load()["sha"] == "' + "ab12" * 16 + '"\n'
    root = make_task({"tests/test_outputs.py": grader(body)})
    messages = [f.message for f in of_rule(lint(root), "ATL401")]
    assert messages and all("ab12" not in m for m in messages)


def test_input_files_in_environment_are_not_unstated(make_task) -> None:
    body = '\n\ndef test_log() -> None:\n    assert (WORKDIR / "logs" / "app.log").read_text()\n'
    root = make_task({"tests/test_outputs.py": grader(body)})
    assert not of_rule(lint(root), "ATL402")
