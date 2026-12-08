"""Configuration files, rule selection, severity overrides and inline suppressions."""

from __future__ import annotations

from pathlib import Path

import pytest

from agent_task_lint.config import (
    ConfigError,
    Layout,
    Settings,
    find_config,
    load_config,
    resolve_settings,
    settings_from_mapping,
)
from agent_task_lint.model import Severity
from agent_task_lint.suppress import parse_suppressions

from helpers import ids, lint, of_rule, read_fixture

CLEAN_TEST = read_fixture("clean-task/tests/test_outputs.py")


def test_atl_toml_is_loaded(tmp_path: Path) -> None:
    (tmp_path / "atl.toml").write_text(
        'ignore = ["ATL4"]\nfail-on = "warning"\nagent-workdir = "/workspace"\n'
        '[severity]\nATL502 = "error"\n[layout]\ninstruction = "PROMPT.md"\n'
    )
    settings = load_config(tmp_path / "atl.toml")
    assert settings.ignore == ("ATL4",)
    assert settings.fail_on is Severity.WARNING
    assert settings.agent_workdir == "/workspace"
    assert settings.severity == {"ATL502": Severity.ERROR}
    assert settings.layout.instruction == "PROMPT.md"
    assert settings.layout.tests == "tests"


def test_pyproject_tool_table_is_discovered(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nname = "x"\n\n[tool.atl]\nselect = ["ATL2"]\n'
    )
    nested = tmp_path / "tasks" / "one"
    nested.mkdir(parents=True)
    assert find_config(nested) == tmp_path / "pyproject.toml"
    assert resolve_settings([nested]).select == ("ATL2",)
    assert resolve_settings([nested], isolated=True).select == ()


def test_pyproject_without_tool_table_is_skipped(tmp_path: Path) -> None:
    (tmp_path / "pyproject.toml").write_text('[project]\nname = "x"\n')
    (tmp_path / "sub").mkdir()
    found = find_config(tmp_path / "sub")
    assert found is None or found.parent != tmp_path


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"colour": "red"}, "unknown config key"),
        ({"ignore": ["ATL999"]}, "does not match any rule"),
        ({"ignore": "ATL401"}, "must be a list"),
        ({"severity": {"ATL401": "fatal"}}, "unknown severity"),
        ({"fail-on": "sometimes"}, "fail-on"),
        ({"layout": {"prompt": "x.md"}}, "unknown layout key"),
        ({"similarity-threshold": "high"}, "must be of type float"),
        ({"search-environment": 1}, "must be of type bool"),
    ],
)
def test_invalid_config_is_rejected(data: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        settings_from_mapping(data)


def test_selection_by_prefix() -> None:
    settings = Settings(select=("ATL2", "ATL501"), ignore=("ATL205",))
    assert settings.is_enabled("ATL201")
    assert settings.is_enabled("ATL501")
    assert not settings.is_enabled("ATL205")
    assert not settings.is_enabled("ATL301")


def test_ignore_and_severity_override_apply(make_task) -> None:
    root = make_task(base="unpinned-image")
    default = lint(root)
    assert of_rule(default, "ATL502")[0].severity is Severity.INFO
    tuned = lint(root, Settings(ignore=("ATL504",), severity={"ATL502": Severity.ERROR}))
    assert "ATL504" not in ids(tuned)
    assert of_rule(tuned, "ATL502")[0].severity is Severity.ERROR


def test_custom_layout(make_task) -> None:
    root = make_task()
    (root / "instruction.md").rename(root / "PROMPT.md")
    assert of_rule(lint(root), "ATL101")
    settings = Settings(layout=Layout(instruction="PROMPT.md"))
    assert lint(root, settings) == []


def test_parse_suppressions() -> None:
    parsed = parse_suppressions(
        "x = 1  # atl: ignore[ATL401, ATL402]\n"
        "# atl: ignore[ATL5]\n"
        "FROM python\n"
        "y = 2  # atl: ignore\n"
        "<!-- atl: ignore-file[ATL107] -->\n"
    )
    assert parsed.suppresses("ATL401", 1) and parsed.suppresses("ATL402", 1)
    assert not parsed.suppresses("ATL403", 1)
    assert parsed.suppresses("ATL501", 3)
    assert parsed.suppresses("ATL999", 4)
    assert parsed.suppresses("ATL107", None)
    assert not parsed.suppresses("ATL401", 2 + 10)


def test_inline_suppression_in_tests(make_task) -> None:
    body = CLEAN_TEST + '\n\ndef test_extra() -> None:\n    assert load_output()["total"] == 11\n'
    root = make_task({"tests/test_outputs.py": body})
    assert of_rule(lint(root), "ATL401")
    suppressed = body.replace("== 11\n", "== 11  # atl: ignore[ATL401]\n")
    root = make_task({"tests/test_outputs.py": suppressed})
    assert not of_rule(lint(root), "ATL401")


def test_suppression_on_previous_line_in_dockerfile(make_task) -> None:
    dockerfile = "FROM python\nWORKDIR /app\n"
    root = make_task({"environment/Dockerfile": dockerfile})
    assert of_rule(lint(root), "ATL501")
    root = make_task({"environment/Dockerfile": "# atl: ignore[ATL501]\n" + dockerfile})
    assert not of_rule(lint(root), "ATL501")


def test_flaky_fixture_uses_an_inline_suppression() -> None:
    from helpers import FIXTURES

    source = (FIXTURES / "flaky-tests" / "tests" / "test_outputs.py").read_text()
    assert "# atl: ignore[ATL402]" in source
    unsuppressed = lint(FIXTURES / "flaky-tests")
    assert unsuppressed == []
