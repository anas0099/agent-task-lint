"""Harbor task layouts: separate verifier, artifacts, grader dependencies and harness
internals should not be reported as task problems (and real problems still are)."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_task_lint.analysis.deps import verifier_dependency_names
from agent_task_lint.config import Settings

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

HARBOR_TOML = """
schema_version = "1.0"
{artifacts}

[task]
name = "example/count-levels"

[agent]
timeout_sec = 600

[verifier]
timeout_sec = 120
{mode}
"""
SEPARATE = 'environment_mode = "separate"'


def harbor(artifacts: str = "", separate: bool = True) -> str:
    return HARBOR_TOML.format(
        artifacts=f"artifacts = {artifacts}" if artifacts else "",
        mode=SEPARATE if separate else "",
    )


HEADER = """
import json
from pathlib import Path

OUTPUT = Path("/app/level_counts.json")
EXPECTED = {"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}
"""


def grader(body: str) -> str:
    return HEADER + body


READS_TMP_REFERENCE = grader(
    "\n\ndef test_matches_reference() -> None:\n"
    '    reference = Path("/tmp/private/expected_counts.json")\n'
    "    assert json.loads(OUTPUT.read_text()) == json.loads(reference.read_text())\n"
)
READS_ANSWER_ARTIFACT = grader(
    "\n\ndef test_answer_module() -> None:\n"
    '    source = Path("answer.py").read_text()\n'
    '    assert "def count" in source\n'
)
TRUSTS_TMP_VERDICT = grader(
    "\n\ndef test_report() -> None:\n"
    '    data = json.loads(Path("/tmp/results.json").read_text())\n'
    '    assert data["passed"] is True\n'
)
VERIFIER_SIDE_PATH = grader(
    "\n\ndef test_against_grader_data() -> None:\n"
    '    table = json.loads(Path("/opt/grader/levels.json").read_text())\n'
    "    assert json.loads(OUTPUT.read_text()) == table\n"
)
UNSTATED_OUTPUT_UNDER_ARTIFACT = grader(
    "\n\ndef test_summary() -> None:\n"
    '    assert Path("/app/output/summary.json").exists()\n'
    "    assert json.loads(OUTPUT.read_text()) == EXPECTED\n"
)
HARNESS_REPORT = grader(
    "\n\ndef test_counts() -> None:\n"
    "    assert json.loads(OUTPUT.read_text()) == EXPECTED\n\n\n"
    "def main() -> int:\n"
    '    details = json.loads(Path("/logs/verifier/reward-details.json").read_text())\n'
    '    tests = [c["reasoning"] for c in details.get("criteria", [])]\n'
    '    Path("/logs/verifier/ctrf.json").write_text(json.dumps({"tests": tests}))\n'
    "    return 0\n"
)
AGENT_KEY = grader(
    "\n\ndef test_totals() -> None:\n"
    '    assert json.loads(OUTPUT.read_text())["grand_total"] == 11\n'
)
WRITES_OWN_KEYS = grader(
    "\n\ndef test_counts() -> None:\n"
    "    result = {}\n"
    '    result["verdict_detail"] = json.loads(OUTPUT.read_text()) == EXPECTED\n'
    '    assert result["verdict_detail"] is True\n'
)
FIXTURE_KEYS = grader(
    "\n\ndef test_against_fixture() -> None:\n"
    '    cases = json.loads((Path(__file__).parent / "fixture.json").read_text())["level_cases"]\n'
    "    assert json.loads(OUTPUT.read_text()) == cases\n"
)
IMPORTS_REWARDKIT = grader(
    "\nimport rewardkit as rk\n\n\n"
    "@rk.criterion\n"
    "def counts(workspace) -> bool:\n"
    "    return json.loads(OUTPUT.read_text()) == EXPECTED\n"
)
REWARDKIT_PYPROJECT = '[project]\nname = "verifier"\ndependencies = ["harbor-rewardkit==0.2.4"]\n'


def swallow(handler: str, body: str = "        assert data == EXPECTED\n") -> str:
    return grader(
        "\n\ndef test_counts() -> None:\n"
        "    try:\n"
        "        data = json.loads(OUTPUT.read_text())\n"
        f"{body}"
        f"{handler}"
    )


STARTER = (
    'def count(lines):\n    """Count log levels in LINES and return a dict."""\n    return {}\n'
)
CHECKER = (
    "import json, sys\n\n\ndef main():\n    data = json.load(open(sys.argv[1]))\n"
    '    assert data["INFO"] == 6, "wrong INFO count"\n    print("ok")\n'
)

CASES = [
    # Harbor required keys -------------------------------------------------------
    RuleCase(
        "ATL103",
        positive={"task.toml": harbor().replace("timeout_sec = 120", "")},
        negative={"task.toml": harbor()},
        note="harbor-defaults",
    ),
    # Separate verifier and artifacts ---------------------------------------------
    RuleCase(
        "ATL306",
        positive={"task.toml": harbor(), "tests/test_outputs.py": READS_TMP_REFERENCE},
        negative={
            "task.toml": harbor('["/app/level_counts.json"]'),
            "tests/test_outputs.py": READS_TMP_REFERENCE,
        },
        note="verifier-private-tmp",
    ),
    RuleCase(
        "ATL306",
        positive={"tests/test_outputs.py": READS_ANSWER_ARTIFACT},
        negative={
            "task.toml": harbor('["/app/answer.py"]'),
            "tests/test_outputs.py": READS_ANSWER_ARTIFACT,
        },
        note="artifact-is-deliverable",
    ),
    RuleCase(
        "ATL307",
        positive={
            "task.toml": harbor('["/tmp/results.json"]'),
            "tests/test_outputs.py": TRUSTS_TMP_VERDICT,
        },
        negative={
            "task.toml": harbor('["/app/level_counts.json"]'),
            "tests/test_outputs.py": TRUSTS_TMP_VERDICT,
        },
        note="separate-verifier",
    ),
    RuleCase(
        "ATL307",
        # Collected from the agent's own service ("main"), so the agent could write it.
        positive={
            "task.toml": harbor('[{ source = "/tmp/results.json", service = "main" }]'),
            "tests/test_outputs.py": TRUSTS_TMP_VERDICT,
        },
        # Written by another service the agent does not run in.
        negative={
            "task.toml": harbor(
                '[{ source = "/tmp/results.json", service = "customer" },'
                ' { source = "/app/level_counts.json", service = "main" }]'
            ),
            "tests/test_outputs.py": TRUSTS_TMP_VERDICT,
        },
        note="sidecar-artifact",
    ),
    RuleCase(
        "ATL402",
        positive={
            "task.toml": harbor('["/app/"]'),
            "tests/test_outputs.py": UNSTATED_OUTPUT_UNDER_ARTIFACT,
        },
        negative={
            "task.toml": harbor('["/app/level_counts.json"]'),
            "tests/test_outputs.py": VERIFIER_SIDE_PATH,
        },
        note="verifier-side-path",
    ),
    RuleCase(
        "ATL402",
        positive={"tests/test_outputs.py": UNSTATED_OUTPUT_UNDER_ARTIFACT},
        negative={"tests/test_outputs.py": HARNESS_REPORT},
        note="harness-logs",
    ),
    # Grader internals ------------------------------------------------------------
    RuleCase(
        "ATL401",
        positive={"tests/test_outputs.py": AGENT_KEY},
        negative={"tests/test_outputs.py": HARNESS_REPORT},
        note="harness-report-keys",
    ),
    RuleCase(
        "ATL401",
        positive={"tests/test_outputs.py": AGENT_KEY},
        negative={"tests/test_outputs.py": WRITES_OWN_KEYS},
        note="keys-the-test-writes",
    ),
    RuleCase(
        "ATL401",
        positive={"tests/test_outputs.py": FIXTURE_KEYS},
        negative={"tests/test_outputs.py": FIXTURE_KEYS, "tests/fixture.json": "{}\n"},
        note="grader-fixture-keys",
    ),
    RuleCase(
        "ATL403",
        positive={"tests/test_outputs.py": IMPORTS_REWARDKIT},
        negative={
            "tests/test_outputs.py": IMPORTS_REWARDKIT,
            "tests/pyproject.toml": REWARDKIT_PYPROJECT,
        },
        note="verifier-dependency",
    ),
    RuleCase(
        "ATL308",
        positive={"tests/test_outputs.py": IMPORTS_REWARDKIT},
        negative={
            "tests/test_outputs.py": IMPORTS_REWARDKIT,
            "tests/Dockerfile": "FROM python:3.12-slim\nRUN pip install --no-cache-dir "
            "pytest==8.3.4 harbor-rewardkit==0.2.4\n",
        },
        note="verifier-dependency",
    ),
    # Swallowed failures ------------------------------------------------------------
    RuleCase(
        "ATL305",
        positive={"tests/test_outputs.py": swallow("    except AssertionError:\n        return\n")},
        negative={
            "tests/test_outputs.py": swallow(
                "    except AssertionError as exc:\n"
                '        return {"score": False, "reasoning": str(exc)}\n'
            )
        },
        note="failing-verdict",
    ),
    RuleCase(
        "ATL305",
        positive={"tests/test_outputs.py": swallow("    except Exception:\n        pass\n")},
        negative={
            "tests/test_outputs.py": swallow(
                "    except Exception as exc:\n        failures.append(exc)\n"
            ).replace(
                "def test_counts() -> None:\n", "failures = []\n\n\ndef test_counts() -> None:\n"
            )
        },
        note="recorded-failure",
    ),
    RuleCase(
        "ATL305",
        positive={"tests/test_outputs.py": swallow("    except Exception:\n        pass\n")},
        negative={
            "tests/test_outputs.py": swallow("    except Exception:\n        data = {}\n", body="")
            + "    assert data == EXPECTED\n"
        },
        note="no-check-in-try",
    ),
    RuleCase(
        "ATL305",
        positive={"tests/test_outputs.py": swallow("    except Exception:\n        print('x')\n")},
        negative={
            "tests/test_outputs.py": swallow(
                "    except Exception as exc:\n"
                '        _reply({"ok": False, "error": str(type(exc))})\n'
            )
        },
        note="reported-failure",
    ),
    # Helpers that assert -----------------------------------------------------------
    RuleCase(
        "ATL302",
        positive={
            "tests/test_outputs.py": grader(
                "\n\nclass TestCounts:\n"
                "    def _load(self):\n        return json.loads(OUTPUT.read_text())\n\n"
                "    def test_counts(self) -> None:\n        self._load()\n"
            )
        },
        negative={
            "tests/test_outputs.py": grader(
                "\n\nclass TestCounts:\n"
                "    def _check(self, data):\n        assert data == EXPECTED\n\n"
                "    def test_counts(self) -> None:\n"
                "        self._check(json.loads(OUTPUT.read_text()))\n"
            )
        },
        note="self-helper",
    ),
    RuleCase(
        "ATL302",
        positive={
            "tests/test_outputs.py": grader(
                "\n\ndef require(ok: bool, message: str) -> None:\n"
                "    if not ok:\n        print(message)\n\n\n"
                "def test_counts() -> None:\n"
                "    require(json.loads(OUTPUT.read_text()) == EXPECTED, 'mismatch')\n"
            )
        },
        negative={
            "tests/test_outputs.py": grader(
                "\n\ndef require(ok: bool, message: str) -> None:\n"
                "    if not ok:\n        raise AssertionError(message)\n\n\n"
                "def test_counts() -> None:\n"
                "    require(json.loads(OUTPUT.read_text()) == EXPECTED, 'mismatch')\n"
            )
        },
        note="raising-helper",
    ),
    # Copies shared between environment/ and tests/ ---------------------------------
    RuleCase(
        "ATL203",
        positive={"tests/check_counts.py": CHECKER, "environment/check_counts.py": CHECKER},
        negative={
            "tests/package.json": '{"name": "app", "version": "1.0.0", "private": true}\n',
            "environment/package.json": '{"name": "app", "version": "1.0.0", "private": true}\n',
            "tests/baseline/counter.py": STARTER,
            "environment/counter.py": STARTER,
            "tests/data/sample_events.csv": "ts,level,message\n" * 10,
            "environment/sample_events.csv": "ts,level,message\n" * 10,
        },
        note="grader-logic-only",
    ),
    RuleCase(
        "ATL203",
        positive={
            "tests/expected_counts.json": '{"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}\n',
            "environment/expected_counts.json": '{"DEBUG": 0, "INFO": 6, "WARNING": 2, '
            '"ERROR": 3}\n',
        },
        note="answer-data",
    ),
    RuleCase(
        "ATL202",
        positive={
            "solution/answer_counts.json": '{"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}\n',
            "solution/counter.py": STARTER.replace("return {}", "return dict(counts)"),
            "environment/answer_counts.json": '{"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}\n',
        },
        negative={
            "solution/helpers.py": STARTER,
            "solution/counter.py": STARTER.replace("return {}", "return dict(counts)"),
            "environment/helpers.py": STARTER,
        },
        note="unchanged-carried-file",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_oracle_that_changes_nothing_is_still_reported(make_task) -> None:
    """If every file the oracle delivers is already in the environment, the task is
    already solved, so identical same-place files are reported."""
    root = make_task({"solution/helpers.py": STARTER, "environment/helpers.py": STARTER})
    assert of_rule(lint(root), "ATL202")


def test_explicit_required_keys_override_harbor_defaults(make_task) -> None:
    root = make_task({"task.toml": harbor()})
    settings = Settings(required_keys=("task.name", "metadata.author_github"))
    messages = [f.message for f in of_rule(lint(root, settings), "ATL103")]
    assert messages == ["task.toml is missing required key `metadata.author_github`"]


def test_flat_task_keeps_the_classic_defaults(make_task) -> None:
    root = make_task(
        {"task.toml": read_fixture("clean-task/task.toml").replace('id = "clean-task"\n', "")}
    )
    assert [f.message for f in of_rule(lint(root), "ATL103")] == [
        "task.toml is missing required key `id`"
    ]


def test_verifier_dependencies_from_manifests_and_install_lines(tmp_path: Path) -> None:
    tests = tmp_path / "tests"
    tests.mkdir()
    (tests / "pyproject.toml").write_text(REWARDKIT_PYPROJECT)
    (tests / "requirements-extra.txt").write_text("python-dateutil>=2  # dates\n-r base.txt\n")
    (tests / "Dockerfile").write_text(
        "FROM python:3.12\nRUN apt-get install -y python3-numpy && \\\n"
        "    pip install --index-url https://x.example/simple Pillow==10 ./local\n"
    )
    (tests / "test.sh").write_text("uvx --with music21 pytest /tests\n")
    names = verifier_dependency_names(sorted(tests.iterdir()))
    assert {"rewardkit", "dateutil", "numpy", "pil", "music21", "pytest"} <= names
    assert "local" not in names and "x_example" not in names
