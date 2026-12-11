"""ATL1xx structure rules: one positive and one negative case each."""

from __future__ import annotations

import pytest

from agent_task_lint.config import Settings

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

CLEAN_INSTRUCTION = read_fixture("clean-task/instruction.md")
CLEAN_CONFIG = read_fixture("clean-task/task.toml")

CASES = [
    RuleCase("ATL101", positive={"solution/solve.sh": None}, note="no-oracle"),
    RuleCase(
        "ATL101",
        positive={"tests/test_outputs.py": None, "tests/test.sh": None},
        note="empty-tests",
    ),
    RuleCase("ATL102", positive={"task.toml": 'id = "clean-task"\ndifficulty = \n'}),
    RuleCase(
        "ATL103",
        positive={"task.toml": CLEAN_CONFIG.replace("[verifier]\ntimeout_sec = 120\n", "")},
    ),
    RuleCase(
        "ATL104",
        positive={"task.toml": CLEAN_CONFIG.replace('"easy"', '"impossible"')},
        negative={"task.toml": CLEAN_CONFIG.replace('"easy"', '"Hard"')},
    ),
    RuleCase(
        "ATL105",
        positive={"task.toml": CLEAN_CONFIG.replace("timeout_sec = 600", "timeout_sec = 0")},
        note="zero",
    ),
    RuleCase(
        "ATL105",
        positive={"task.toml": CLEAN_CONFIG.replace("timeout_sec = 600", "timeout_sec = 999999")},
        negative={"task.toml": CLEAN_CONFIG.replace("timeout_sec = 600", "timeout_sec = 3600.5")},
        note="range",
    ),
    RuleCase("ATL106", positive={"instruction.md": "# Task\n\nCount the levels.\n"}),
    RuleCase(
        "ATL107",
        positive={"instruction.md": CLEAN_INSTRUCTION + "\nOutput format: TBD.\n"},
        negative={"instruction.md": CLEAN_INSTRUCTION + "\nThis is not a todo list app.\n"},
    ),
    RuleCase(
        "ATL108",
        positive={"tests/test_outputs.py": "def test_broken(:\n    pass\n"},
        note="syntax",
    ),
    RuleCase(
        "ATL108",
        positive={"tests/test_outputs.py": "def helper():\n    return 1\n"},
        negative={"tests/helpers.py": "def helper():\n    return 1\n"},
        note="no-tests",
    ),
    RuleCase(
        "ATL108",
        # The base class is not a test class, so only inheritance makes these tests.
        positive={
            "tests/test_outputs.py": """
                class Excerpt:
                    def check(self):
                        assert True

                class TestExcerptA(Excerpt):
                    pass
                """
        },
        negative={
            "tests/test_outputs.py": """
                class Excerpt:
                    def test_score(self):
                        assert True

                class TestExcerptA(Excerpt):
                    pass
                """
        },
        note="inherited-tests",
    ),
    RuleCase(
        "ATL108",
        positive={"tests/test_scoring.py": "def score():\n    return 1\n"},
        negative={
            "tests/test_scoring.py": "def score():\n    return 1\n",
            "tests/checks.py": "import test_scoring as domain\n\ndomain.score()\n",
        },
        note="imported-helper",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_dockerfile_can_be_optional(make_task) -> None:
    root = make_task({"environment/Dockerfile": None})
    assert of_rule(lint(root), "ATL101")
    assert not of_rule(lint(root, Settings(require_dockerfile=False)), "ATL101")


def test_toml_error_reports_line(make_task) -> None:
    root = make_task({"task.toml": 'id = "x"\n\ndifficulty = \n'})
    (finding,) = of_rule(lint(root), "ATL102")
    assert finding.line == 3


def test_timeout_finding_points_at_key(make_task) -> None:
    root = make_task({"task.toml": CLEAN_CONFIG.replace("timeout_sec = 120", "timeout_sec = -1")})
    (finding,) = of_rule(lint(root), "ATL105")
    assert finding.path is not None and finding.path.name == "task.toml"
    assert finding.line == CLEAN_CONFIG.splitlines().index("timeout_sec = 120") + 1
