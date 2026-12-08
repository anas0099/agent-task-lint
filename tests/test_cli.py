"""The `atl` command line: exit codes, formats, options and scaffolding."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from agent_task_lint import __version__
from agent_task_lint.cli import main
from agent_task_lint.registry import all_rules

from helpers import FIXTURES


def run(capsys: pytest.CaptureFixture[str], *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def test_check_clean_task_exits_zero(capsys) -> None:
    code, out, _ = run(capsys, "check", "--isolated", str(FIXTURES / "clean-task"))
    assert code == 0
    assert "All checks passed" in out


def test_check_broken_task_exits_one(capsys) -> None:
    code, out, _ = run(capsys, "check", "--isolated", str(FIXTURES / "leaky-dockerfile"))
    assert code == 1
    assert "ATL201" in out


def test_warnings_only_pass_by_default_and_fail_when_asked(capsys) -> None:
    task = str(FIXTURES / "unstated-literal")
    assert run(capsys, "check", "--isolated", task)[0] == 0
    assert run(capsys, "check", "--isolated", "--fail-on", "warning", task)[0] == 1
    assert run(capsys, "check", "--isolated", "--fail-on", "never", str(FIXTURES))[0] == 0


def test_select_and_ignore(capsys) -> None:
    task = str(FIXTURES / "unpinned-image")
    code, out, _ = run(capsys, "check", "--isolated", "--format", "json", "--select", "ATL50", task)
    rules = {f["rule"] for t in json.loads(out)["tasks"] for f in t["findings"]}
    assert rules and all(r.startswith("ATL50") for r in rules)
    code, out, _ = run(
        capsys, "check", "--isolated", "--format", "json", "--ignore", "ATL504,ATL505", task
    )
    rules = {f["rule"] for t in json.loads(out)["tasks"] for f in t["findings"]}
    assert not rules & {"ATL504", "ATL505"}
    assert code == 0, "only warnings remain once the errors are ignored"


def test_sarif_written_to_file(tmp_path: Path, capsys) -> None:
    out_file = tmp_path / "reports" / "atl.sarif"
    code, out, _ = run(
        capsys, "check", "--isolated", "--format", "sarif", "-o", str(out_file), str(FIXTURES)
    )
    assert code == 1
    assert out == ""
    sarif = json.loads(out_file.read_text())
    assert sarif["version"] == "2.1.0"
    assert len(sarif["runs"][0]["results"]) > 20


def test_usage_errors_exit_two(tmp_path: Path, capsys) -> None:
    code, _, err = run(capsys, "check", str(tmp_path / "missing"))
    assert code == 2 and "no such file" in err
    code, _, err = run(capsys, "check", str(tmp_path))
    assert code == 2 and "no task found" in err
    code, _, err = run(capsys, "check", "--select", "ATL999", str(FIXTURES / "clean-task"))
    assert code == 2 and "does not match any rule" in err
    bad = tmp_path / "atl.toml"
    bad.write_text("colour = 'red'\n")
    code, _, err = run(capsys, "check", "--config", str(bad), str(FIXTURES / "clean-task"))
    assert code == 2 and "unknown config key" in err


def test_config_file_is_discovered_from_the_task_path(tmp_path: Path, capsys) -> None:
    import shutil

    shutil.copytree(FIXTURES / "unpinned-image", tmp_path / "tasks" / "unpinned-image")
    (tmp_path / "atl.toml").write_text('ignore = ["ATL504", "ATL505"]\n')
    code, out, _ = run(capsys, "check", str(tmp_path / "tasks"))
    assert code == 0
    assert "ATL504" not in out


def test_rules_listing_formats(capsys) -> None:
    code, out, _ = run(capsys, "rules")
    assert code == 0
    assert out.count("\nATL") + 1 == len(all_rules())
    code, out, _ = run(capsys, "rules", "--format", "json")
    payload = json.loads(out)
    assert {r["id"] for r in payload} == {r.id for r in all_rules()}
    assert all(r["runtime"] == r["id"].startswith("ATL6") for r in payload)
    code, out, _ = run(capsys, "rules", "--format", "markdown")
    assert "| `ATL201` | error |" in out


def test_new_scaffold_passes_check_and_verify(tmp_path: Path, capsys) -> None:
    code, out, _ = run(capsys, "new", "hello-task", "--dir", str(tmp_path))
    assert code == 0 and "Created" in out
    task = tmp_path / "hello-task"
    assert (task / "solution" / "solve.sh").stat().st_mode & 0o111
    code, out, _ = run(capsys, "check", "--isolated", str(task))
    assert code == 0, out
    assert "All checks passed" in out
    code, out, _ = run(capsys, "verify", "--isolated", "--backend", "local", str(task))
    assert code == 0, out
    code, _, err = run(capsys, "new", "hello-task", "--dir", str(tmp_path))
    assert code == 2 and "already exists" in err
    code, _, err = run(capsys, "new", "Bad Name", "--dir", str(tmp_path))
    assert code == 2 and "invalid task name" in err


def test_verify_exit_codes(capsys) -> None:
    code, out, _ = run(
        capsys,
        "verify",
        "--isolated",
        "--backend",
        "local",
        "--repeat",
        "1",
        str(FIXTURES / "null-agent-passes"),
    )
    assert code == 1
    assert "ATL602" in out and "null agent" in out
    code, out, _ = run(
        capsys,
        "verify",
        "--isolated",
        "--backend",
        "local",
        "--repeat",
        "1",
        "--format",
        "json",
        "--with-lint",
        str(FIXTURES / "clean-task"),
    )
    assert code == 0
    task = json.loads(out)["tasks"][0]
    assert [r["agent"] for r in task["runs"]] == ["oracle", "null"]
    code, _, err = run(capsys, "verify", "--repeat", "0", str(FIXTURES / "clean-task"))
    assert code == 2 and "--repeat" in err


def test_module_entry_point_and_version() -> None:
    completed = subprocess.run(
        [sys.executable, "-m", "agent_task_lint", "--version"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert completed.stdout.strip() == f"agent-task-lint {__version__}"
