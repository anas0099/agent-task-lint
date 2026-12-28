"""ATL3xx reward-hacking rules."""

from __future__ import annotations

import pytest

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

HEADER = """
import json
import os
import subprocess
from pathlib import Path

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
OUTPUT = WORKDIR / "level_counts.json"
EXPECTED = {"DEBUG": 0, "INFO": 6, "WARNING": 2, "ERROR": 3}
"""
CONTENT_TEST = """

def test_counts() -> None:
    assert json.loads(OUTPUT.read_text()) == EXPECTED
"""
CLEAN_TEST_SH = read_fixture("clean-task/tests/test.sh")
CLEAN_TOML = read_fixture("clean-task/task.toml")
WITHOUT_NOCONFTEST = CLEAN_TEST_SH.replace("--noconftest ", "")
WITHOUT_CONFIG = CLEAN_TEST_SH.replace("-c /dev/null ", "")
RUN_PYTEST = "pytest --noconftest -c /dev/null /tests/test_outputs.py"
WRITE_REWARD = "[ $code = 0 ] && echo 1 > /logs/verifier/reward.txt\n"
COMPARES_ORACLE = (
    "    assert json.loads(OUTPUT.read_text()) == "
    'json.loads(Path("/app/oracle.json").read_text())\n'
)
TRACE_RUNNER = """
def testid(value: str) -> str:
    return f'[data-testid="{value}"]'
"""


def grader(body: str, *, with_content: bool = False) -> dict[str, str]:
    source = HEADER + body + (CONTENT_TEST if with_content else "")
    return {"tests/test_outputs.py": source}


CASES = [
    RuleCase(
        "ATL301",
        positive=grader("\n\ndef test_ok() -> None:\n    assert True\n", with_content=True),
        note="assert-true",
    ),
    RuleCase(
        "ATL301",
        positive=grader(
            '\n\ndef test_tuple() -> None:\n    assert (OUTPUT.exists(), "output missing")\n'
        ),
        negative=grader('\n\ndef test_msg() -> None:\n    assert OUTPUT.exists(), "missing"\n'),
        note="tuple",
    ),
    RuleCase(
        "ATL302",
        positive=grader("\n\ndef test_loads() -> None:\n    json.loads(OUTPUT.read_text())\n"),
        negative=grader(
            "\n\ndef check(data: dict) -> None:\n    assert data == EXPECTED\n\n\n"
            "def test_via_helper() -> None:\n    check(json.loads(OUTPUT.read_text()))\n"
        ),
    ),
    RuleCase(
        "ATL302",
        # pytest collects the whole directory, so testid() really is a test.
        positive={
            **grader(
                "\nfrom test_trace_runner import testid\n\n\n"
                "def test_counts() -> None:\n"
                '    assert testid("x") and json.loads(OUTPUT.read_text()) == EXPECTED\n'
            ),
            "tests/test_trace_runner.py": TRACE_RUNNER,
        },
        # pytest only runs test_outputs.py; test_trace_runner.py is its helper module.
        negative={
            **grader(
                "\nfrom test_trace_runner import testid\n\n\n"
                "def test_counts() -> None:\n"
                '    assert testid("x") and json.loads(OUTPUT.read_text()) == EXPECTED\n'
            ),
            "tests/test_trace_runner.py": TRACE_RUNNER,
            "tests/test.sh": CLEAN_TEST_SH.replace(
                '"${ATL_TESTS_DIR:-/tests}"', '"${ATL_TESTS_DIR:-/tests}/test_outputs.py" -rA'
            ),
        },
        note="helper-module",
    ),
    RuleCase(
        "ATL303",
        positive=grader(
            "\n\ndef test_exists() -> None:\n    assert OUTPUT.exists()\n\n\n"
            "def test_not_empty() -> None:\n    assert os.path.getsize(OUTPUT) > 0\n"
        ),
        negative=grader(
            "\n\ndef test_exists() -> None:\n    assert OUTPUT.exists()\n", with_content=True
        ),
    ),
    RuleCase(
        "ATL304",
        positive=grader(
            '\n\ndef test_runs() -> None:\n    proc = subprocess.run(["python3", "count.py"])\n'
            "    assert proc.returncode == 0\n"
        ),
        negative=grader(
            '\n\ndef test_runs() -> None:\n    proc = subprocess.run(["python3", "count.py"],'
            " capture_output=True, text=True)\n    assert proc.returncode == 0\n"
            '    assert "INFO" in proc.stdout\n'
        ),
    ),
    RuleCase(
        "ATL305",
        positive=grader(
            "\n\ndef test_counts() -> None:\n    try:\n"
            "        assert json.loads(OUTPUT.read_text()) == EXPECTED\n    except:\n        pass\n"
        ),
        negative=grader(
            "\n\ndef test_counts() -> None:\n    try:\n"
            "        data = json.loads(OUTPUT.read_text())\n"
            "    except ValueError:\n        data = None\n    assert data == EXPECTED\n"
        ),
        note="bare-except",
    ),
    RuleCase(
        "ATL305",
        positive=grader(
            "\nimport contextlib\n\n\ndef test_counts() -> None:\n"
            "    with contextlib.suppress(AssertionError):\n"
            "        assert json.loads(OUTPUT.read_text()) == EXPECTED\n"
        ),
        negative=grader(
            "\n\ndef test_counts() -> None:\n    try:\n"
            "        assert json.loads(OUTPUT.read_text()) == EXPECTED\n"
            "    except Exception:\n        print('debug info')\n        raise\n"
        ),
        note="suppress",
    ),
    RuleCase(
        "ATL306",
        positive=grader(
            "\n\ndef test_matches_reference() -> None:\n"
            '    reference = WORKDIR / "expected_counts.json"\n'
            "    assert json.loads(OUTPUT.read_text()) == json.loads(reference.read_text())\n"
        ),
        negative=grader(
            "\n\ndef test_matches_reference() -> None:\n"
            '    reference = Path(__file__).parent / "expected_counts.json"\n'
            "    assert json.loads(OUTPUT.read_text()) == json.loads(reference.read_text())\n"
        ),
    ),
    RuleCase(
        "ATL306",
        # Copying from a path the agent controls does not make the reference trusted.
        positive=grader(
            "\nimport shutil\n\n\ndef test_matches_oracle() -> None:\n"
            '    shutil.copyfile("/app/backup.json", "/app/oracle.json")\n' + COMPARES_ORACLE
        ),
        negative=grader(
            '\nimport shutil\n\nTRUSTED = "/tests/oracle.json"\n\n\n'
            "def test_matches_oracle() -> None:\n"
            '    shutil.copyfile(TRUSTED, "/app/oracle.json")\n' + COMPARES_ORACLE
        ),
        note="trusted-copy-python",
    ),
    RuleCase(
        "ATL306",
        positive=grader("\n\ndef test_matches_oracle() -> None:\n" + COMPARES_ORACLE),
        negative={
            **grader("\n\ndef test_matches_oracle() -> None:\n" + COMPARES_ORACLE),
            "tests/test.sh": CLEAN_TEST_SH.replace(
                "python3 -m pytest",
                "install -m 0644 /tests/oracle.json /app/oracle.json\npython3 -m pytest",
            ),
        },
        note="trusted-copy-shell",
    ),
    RuleCase(
        "ATL306",
        positive=grader(
            '\n\ndef test_runs() -> None:\n    assert Path("/app/reference_solution.py").exists()\n'
        ),
        negative=grader(
            '\n\ndef test_compiles() -> None:\n    assert Path("/app/solution.cpp").exists()\n'
        ),
        note="solution-program",
    ),
    RuleCase(
        "ATL307",
        positive=grader(
            "\n\ndef test_report() -> None:\n"
            '    data = json.loads((WORKDIR / "results.json").read_text())\n'
            '    assert data["passed"] is True\n'
        ),
        negative=grader(
            "\n\ndef test_report() -> None:\n"
            '    data = json.loads((WORKDIR / "results.json").read_text())\n'
            "    assert data == EXPECTED\n"
        ),
    ),
    RuleCase(
        "ATL308",
        positive=grader(
            "\n\ndef test_function() -> None:\n    from level_tool import count_levels\n\n"
            '    assert count_levels("x INFO y") == {"INFO": 1}\n'
        ),
        negative=grader("", with_content=True),
    ),
    RuleCase(
        "ATL309",
        positive=grader(
            "\nimport urllib.request\n\n\ndef test_against_remote() -> None:\n"
            '    remote = urllib.request.urlopen("https://data.example.org/levels.json").read()\n'
            "    assert json.loads(OUTPUT.read_text()) == json.loads(remote)\n"
        ),
        negative=grader(
            "\nimport urllib.request\n\n\ndef test_service() -> None:\n"
            '    body = urllib.request.urlopen("http://localhost:8000/health").read()\n'
            '    assert body == b"ok"\n',
            with_content=True,
        ),
        note="python",
    ),
    RuleCase(
        "ATL309",
        positive={
            "tests/test.sh": CLEAN_TEST_SH
            + "curl -fsSL https://data.example.org/levels.json -o /tmp/levels.json\n"
        },
        note="shell",
    ),
    RuleCase(
        "ATL310",
        positive=grader(
            "\nimport random\n\n\ndef test_random_level() -> None:\n"
            "    level = random.choice(sorted(EXPECTED))\n"
            "    assert json.loads(OUTPUT.read_text())[level] == EXPECTED[level]\n"
        ),
        negative=grader(
            "\nimport random\n\nrandom.seed(7)\n\n\ndef test_random_level() -> None:\n"
            "    level = random.choice(sorted(EXPECTED))\n"
            "    assert json.loads(OUTPUT.read_text())[level] == EXPECTED[level]\n"
        ),
    ),
    RuleCase(
        "ATL311",
        positive=grader(
            "\nimport pytest\n\n\n@pytest.mark.xfail\ndef test_counts() -> None:\n"
            "    assert json.loads(OUTPUT.read_text()) == EXPECTED\n"
        ),
        note="xfail",
    ),
    RuleCase(
        "ATL311",
        positive=grader(
            "\nimport pytest\n\n\ndef test_with_tool() -> None:\n"
            '    tool = pytest.importorskip("level_tool")\n'
            "    assert tool.count() == EXPECTED\n"
        ),
        note="importorskip",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": CLEAN_TEST_SH.replace('/tests}"\n', '/tests}" || true\n')},
        note="or-true",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": CLEAN_TEST_SH.replace("set -euo pipefail\n", "") + "exit 0\n"},
        negative={"tests/test.sh": CLEAN_TEST_SH + "exit 0\n"},
        note="final-exit",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": f"{RUN_PYTEST}\nexit 0\n"},
        negative={"tests/test.sh": f"{RUN_PYTEST}\ncode=$?\n{WRITE_REWARD}exit 0\n"},
        note="final-exit-with-reward-file",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": f"if {RUN_PYTEST} | tee /tmp/log; then\n  {WRITE_REWARD}fi\n"},
        negative={
            "tests/test.sh": "#!/bin/bash\nset -o pipefail\n"
            f"if {RUN_PYTEST} | tee /tmp/log; then\n  {WRITE_REWARD}fi\n"
        },
        note="pipe-in-if",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": f"{RUN_PYTEST} 2>&1 | tee /tmp/log\ncode=$?\n{WRITE_REWARD}"},
        negative={
            "tests/test.sh": f"{RUN_PYTEST} 2>&1 | tee /tmp/log\n"
            f"code=${{PIPESTATUS[0]}}\n{WRITE_REWARD}"
        },
        note="pipe-then-status",
    ),
    RuleCase(
        "ATL312",
        positive={"tests/test.sh": f"{RUN_PYTEST} | tee /tmp/log\n"},
        negative={
            "tests/test.sh": f"{RUN_PYTEST} -k 'a|b' | tee /tmp/log\n"
            "python3 /tests/parse.py /tmp/log > /logs/verifier/reward.txt\n"
        },
        note="pipe-last-command",
    ),
    RuleCase(
        "ATL313",
        positive={"tests/test.sh": WITHOUT_NOCONFTEST},
        negative={"tests/test.sh": CLEAN_TEST_SH},
        note="flag",
    ),
    RuleCase(
        "ATL313",
        positive={
            "tests/test.sh": (
                "#!/bin/bash\n"
                "uvx -p 3.13 --with pytest==8.4.1 \\\n"
                "  pytest --ctrf /logs/verifier/ctrf.json /tests/test_outputs.py -rA\n"
            )
        },
        negative={
            "tests/test.sh": (
                "#!/bin/bash\n"
                "export PYTEST_ADDOPTS='--noconftest'\n"
                "uvx -p 3.13 --with pytest==8.4.1 pytest /tests/test_outputs.py -rA\n"
            )
        },
        note="uvx-template",
    ),
    RuleCase(
        "ATL313",
        positive={"tests/test.sh": WITHOUT_NOCONFTEST},
        negative={
            "tests/test.sh": WITHOUT_NOCONFTEST,
            "tests/pytest.ini": "[pytest]\naddopts = --noconftest\n",
        },
        note="ini-addopts",
    ),
    RuleCase(
        "ATL313",
        positive={"tests/test.sh": WITHOUT_NOCONFTEST},
        negative={
            "tests/test.sh": WITHOUT_NOCONFTEST,
            "task.toml": CLEAN_TOML.replace("[agent]\n", '[agent]\nuser = "agent"\n'),
        },
        note="non-root-agent",
    ),
    RuleCase(
        "ATL313",
        positive={
            "tests/test.sh": WITHOUT_NOCONFTEST,
            "task.toml": CLEAN_TOML.replace("[agent]\n", '[agent]\nuser = "root"\n'),
        },
        negative={
            "tests/test.sh": WITHOUT_NOCONFTEST,
            "task.toml": CLEAN_TOML.replace(
                "[verifier]\n", '[verifier]\nenvironment_mode = "separate"\n'
            ),
        },
        note="separate-verifier",
    ),
    RuleCase(
        "ATL314",
        positive={"tests/test.sh": WITHOUT_CONFIG},
        negative={"tests/test.sh": CLEAN_TEST_SH},
        note="flag",
    ),
    RuleCase(
        "ATL314",
        positive={"tests/test.sh": WITHOUT_CONFIG + "pytest --co -q /tests\n"},
        negative={
            "tests/test.sh": WITHOUT_CONFIG.replace("--noconftest", "--config-file=/dev/null")
        },
        note="long-flag",
    ),
    RuleCase(
        "ATL314",
        positive={
            "tests/test.sh": WITHOUT_CONFIG,
            "tests/pyproject.toml": '[project]\nname = "grader"\n',
        },
        negative={"tests/test.sh": WITHOUT_CONFIG, "tests/pytest.ini": ""},
        note="shipped-config",
    ),
    RuleCase(
        "ATL314",
        positive={"tests/test.sh": "export PYTEST_ADDOPTS='--noconftest'\n" + WITHOUT_CONFIG},
        negative={"tests/test.sh": "export PYTEST_ADDOPTS='-c /dev/null'\n" + WITHOUT_CONFIG},
        note="addopts",
    ),
    RuleCase(
        "ATL314",
        positive={"tests/test.sh": WITHOUT_CONFIG},
        negative={
            "tests/test.sh": WITHOUT_CONFIG,
            "task.toml": CLEAN_TOML.replace("[agent]\n", '[agent]\nuser = "agent"\n'),
        },
        note="non-root-agent",
    ),
    RuleCase(
        "ATL314",
        positive={"tests/test.sh": WITHOUT_CONFIG},
        negative={
            "tests/test.sh": WITHOUT_CONFIG,
            "task.toml": CLEAN_TOML.replace(
                "[verifier]\n", '[verifier]\nenvironment_mode = "separate"\n'
            ),
        },
        note="separate-verifier",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_swallowed_assert_does_not_count_as_content(make_task) -> None:
    """A content check inside `except: pass` is neutralized, so ATL304 still fires."""
    root = make_task(base="trivial-tests")
    findings = lint(root)
    assert of_rule(findings, "ATL304")
    assert of_rule(findings, "ATL305")


def test_skipped_tests_do_not_count(make_task) -> None:
    root = make_task(
        grader(
            "\nimport pytest\n\n\ndef test_exists() -> None:\n    assert OUTPUT.exists()\n\n\n"
            "@pytest.mark.skip\ndef test_counts() -> None:\n"
            "    assert json.loads(OUTPUT.read_text()) == EXPECTED\n"
        )
    )
    assert of_rule(lint(root), "ATL303")


def test_unittest_style_assertions_are_understood(make_task) -> None:
    root = make_task(
        grader(
            "\nimport unittest\n\n\nclass TestOutput(unittest.TestCase):\n"
            "    def test_trivial(self) -> None:\n        self.assertTrue(True)\n\n"
            "    def test_counts(self) -> None:\n"
            "        self.assertEqual(json.loads(OUTPUT.read_text()), EXPECTED)\n"
        )
    )
    findings = lint(root)
    assert of_rule(findings, "ATL301")
    assert not of_rule(findings, "ATL302")
    assert not of_rule(findings, "ATL303")
