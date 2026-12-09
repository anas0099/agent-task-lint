"""``atl verify --mutations``: ATL605 grader-ignores-output and ATL606 constant-command-passes.

Everything runs on the local backend, so these tests need Python but no Docker.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from agent_task_lint.config import ConfigError, Settings, settings_from_mapping
from agent_task_lint.task import TaskContext
from agent_task_lint.verify import DockerBackend, LocalBackend, PhaseTimeouts, verify_task
from agent_task_lint.verify.base import Hooks
from agent_task_lint.verify.mutation import plan_mutations

from helpers import FIXTURES, ids, read_fixture

LEDGER_TESTS = read_fixture("constant-command/tests/test_outputs.py")
CLEAN_TESTS = read_fixture("clean-task/tests/test_outputs.py")


def mutate(root: Path, settings: Settings | None = None, **kwargs):
    kwargs.setdefault("repeat", 1)
    kwargs.setdefault("mutations", True)
    return verify_task(root, settings or Settings(), LocalBackend(), **kwargs)


def mutants(result) -> dict[str, bool]:
    return {run.label: run.passed for run in result.runs if run.agent == "mutant"}


# ATL606 constant-command-passes ----------------------------------------------------


def test_command_checked_on_one_input_is_reported() -> None:
    """(a) `ledger total` is graded on one file: replaying its first output passes."""
    result = mutate(FIXTURES / "constant-command")
    assert ids(result.findings) == {"ATL606"}
    (finding,) = result.findings
    assert "`ledger total`" in finding.message
    assert "hardcoded" in finding.message and "(1 call during the tests)" in finding.message
    assert finding.path is not None and finding.path.name == "test_outputs.py"
    assert finding.line == 23
    # `ledger report` is graded on two files, so its replay fails.
    assert mutants(result) == {
        "mutation: replay `ledger total`": True,
        "mutation: replay `ledger report`": False,
    }
    assert [run.agent for run in result.runs[:3]] == ["oracle", "null", "recorder"]
    assert result.runs[2].passed
    assert result.notes and result.notes[-1].startswith("mutations: 2 run, 1 survived")


def test_command_checked_on_two_inputs_is_quiet(make_task) -> None:
    """(b) The same CLI, with `total` checked on both files: every replay fails."""
    tests = LEDGER_TESTS.replace(
        '    assert float(ledger("total", str(DATA / "january.csv"))) == 412.75\n',
        '    assert float(ledger("total", str(DATA / "january.csv"))) == 412.75\n'
        '    assert float(ledger("total", str(DATA / "february.csv"))) == 159.99\n',
    )
    assert tests != LEDGER_TESTS
    root = make_task({"tests/test_outputs.py": tests}, base="constant-command")
    result = mutate(root)
    assert result.findings == []
    assert mutants(result) == {
        "mutation: replay `ledger total`": False,
        "mutation: replay `ledger report`": False,
    }


def test_replay_rewrites_output_files(make_task) -> None:
    """A subcommand that writes `--out FILE` is replayed by writing the recorded file."""
    tests = LEDGER_TESTS.replace('        "february.csv": {"food": 60.0, "office": 99.99},\n', "")
    tests = tests.replace(
        '    assert float(ledger("total", str(DATA / "january.csv"))) == 412.75\n',
        '    for name in ("january.csv", "february.csv"):\n'
        '        assert ledger("total", str(DATA / name)) != ""\n'
        '    assert float(ledger("total", str(DATA / "february.csv"))) == 159.99\n',
    )
    root = make_task({"tests/test_outputs.py": tests}, base="constant-command")
    result = mutate(root)
    assert ids(result.findings) == {"ATL606"}
    (finding,) = result.findings
    assert "`ledger report`" in finding.message
    assert mutants(result)["mutation: replay `ledger report`"] is True
    assert mutants(result)["mutation: replay `ledger total`"] is False


def test_program_that_crashes_when_wrapped_falls_back_to_file_mutations(make_task) -> None:
    """Tests that run the program with bash cannot run the Python recorder; files still
    get mutated after a files-only recording run."""
    tests = CLEAN_TESTS + (
        "\n\ndef test_helper_script_prints_the_counts() -> None:\n"
        "    import subprocess\n\n"
        '    script = str(WORKDIR / "show.sh")\n'
        '    done = subprocess.run(["bash", script], capture_output=True, text=True)\n'
        "    assert json.loads(done.stdout) == EXPECTED\n"
    )
    solve = read_fixture("clean-task/solution/solve.sh") + (
        "printf '#!/usr/bin/env bash\\ncat level_counts.json\\n' > show.sh\nchmod +x show.sh\n"
    )
    root = make_task({"tests/test_outputs.py": tests, "solution/solve.sh": solve})
    result = mutate(root)
    assert result.findings == []
    recorders = [run for run in result.runs if run.agent == "recorder"]
    assert [run.passed for run in recorders] == [False, True]
    assert recorders[1].label == "mutation: record (files only)"
    assert "mutation: delete level_counts.json" in mutants(result)


# ATL605 grader-ignores-output ------------------------------------------------------


def test_existence_only_check_is_reported(make_task) -> None:
    """(c) The tests only check that the output file exists: emptying it passes."""
    tests = (
        "import os\nfrom pathlib import Path\n\n"
        'WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))\n\n\n'
        "def test_output_exists() -> None:\n"
        '    assert (WORKDIR / "level_counts.json").is_file()\n'
    )
    root = make_task({"tests/test_outputs.py": tests})
    result = mutate(root)
    assert ids(result.findings) == {"ATL605"}
    (finding,) = result.findings
    assert "`level_counts.json` is emptied" in finding.message
    assert finding.line == 8
    assert mutants(result) == {
        "mutation: delete level_counts.json": False,
        "mutation: empty level_counts.json": True,
    }


def test_output_the_tests_never_read_is_reported_once(make_task) -> None:
    solve = read_fixture("clean-task/solution/solve.sh") + "wc -l < logs/app.log > summary.txt\n"
    tests = CLEAN_TESTS + "\n\n# The task also asks for summary.txt, but nothing here reads it.\n"
    root = make_task({"tests/test_outputs.py": tests, "solution/solve.sh": solve})
    result = mutate(root)
    assert ids(result.findings) == {"ATL605"}
    (finding,) = result.findings
    assert "`summary.txt` is deleted" in finding.message
    # The empty mutation of an already caught file is not run.
    assert mutants(result) == {
        "mutation: delete level_counts.json": False,
        "mutation: delete summary.txt": True,
        "mutation: empty level_counts.json": False,
    }


def test_content_check_is_quiet() -> None:
    """(d) The clean task compares the output to expected counts: both mutations fail."""
    result = mutate(FIXTURES / "clean-task")
    assert result.findings == []
    assert mutants(result) == {
        "mutation: delete level_counts.json": False,
        "mutation: empty level_counts.json": False,
    }


def test_output_rebuilt_by_the_tests_is_not_reported(make_task) -> None:
    """If the tests regenerate the file themselves, the oracle's copy never mattered,
    but nothing an agent could skip either: no finding."""
    script = (
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'cd "${ATL_WORKDIR:-/app}"\n'
        'bash "$ATL_SOLUTION_DIR/solve.sh"\n'
        'python3 -m pytest -q -p no:cacheprovider "${ATL_TESTS_DIR:-/tests}"\n'
    )
    root = make_task({"tests/test.sh": script})
    result = mutate(root)
    assert result.findings == []
    assert mutants(result)["mutation: delete level_counts.json"] is True


# Options --------------------------------------------------------------------------


def test_mutations_are_off_by_default() -> None:
    result = verify_task(FIXTURES / "constant-command", Settings(), LocalBackend(), repeat=1)
    assert result.findings == []
    assert [run.agent for run in result.runs] == ["oracle", "null"]
    assert result.notes == []


def test_config_turns_mutations_on_and_caps_them() -> None:
    settings = settings_from_mapping({"mutations": True, "mutation-limit": 1})
    result = verify_task(FIXTURES / "constant-command", settings, LocalBackend(), repeat=1)
    assert ids(result.findings) == {"ATL606"}
    assert len(mutants(result)) == 1
    assert "1 more skipped (mutation-limit 1)" in result.notes[-1]


def test_ignoring_the_rules_skips_the_mutation_runs() -> None:
    result = mutate(FIXTURES / "constant-command", Settings(ignore=("ATL605", "ATL606")))
    assert [run.agent for run in result.runs] == ["oracle", "null"]


def test_mutations_need_a_passing_oracle(make_task) -> None:
    root = make_task({"solution/solve.sh": "#!/usr/bin/env bash\nexit 3\n"})
    result = mutate(root)
    assert ids(result.findings) == {"ATL601"}
    assert all(run.agent in ("oracle", "null") for run in result.runs)
    assert result.notes == ["mutations skipped: the oracle must pass every run first"]


def test_mutations_skip_a_task_the_null_agent_passes() -> None:
    result = mutate(FIXTURES / "null-agent-passes")
    assert ids(result.findings) == {"ATL602"}
    assert result.notes == ["mutations skipped: the null agent already passes"]


@pytest.mark.parametrize(
    ("data", "message"),
    [
        ({"mutations": "yes"}, "must be of type bool"),
        ({"mutation-limit": 0}, "at least 1"),
        ({"mutation-limit": 2.5}, "must be of type int"),
    ],
)
def test_invalid_mutation_config_is_rejected(data: dict, message: str) -> None:
    with pytest.raises(ConfigError, match=message):
        settings_from_mapping(data)


def test_planner_skips_argument_free_calls_and_orders_mutations() -> None:
    ctx = TaskContext(FIXTURES / "constant-command", Settings())
    calls = [
        {"exe": "ledger", "sub": "version", "argv": ["version"]},
        {"exe": "ledger", "sub": "total", "argv": ["total", "a.csv"]},
        {"exe": "ledger", "sub": "total", "argv": ["total", "b.csv"]},
    ]
    before = {"data/january.csv": {"digest": "1", "exec": False}}
    after = {
        **before,
        "ledger": {"digest": "2", "exec": True},
        "notes.txt": {"digest": "3", "exec": False},
    }
    plan = plan_mutations(ctx, before, after, calls)
    # `version` takes no input; notes.txt is not mentioned by the tests.
    assert [(m.kind, m.command, m.calls, m.distinct) for m in plan] == [
        ("replay", "ledger total", 2, 2),
    ]


# Docker backend -------------------------------------------------------------------


def test_docker_backend_runs_hooks_in_order(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def fake(command, timeout=None):
        calls.append(list(command))
        return subprocess.CompletedProcess(command, 0, stdout="", stderr=None)

    hooks = Hooks(
        files={"a.txt": "x"},
        pre_agent="echo pre",
        post_agent="echo post",
        post_tests="echo after",
        collect=tmp_path / "collect",
    )
    ctx = TaskContext(FIXTURES / "clean-task", Settings())
    run = DockerBackend(runner=fake).run(
        ctx, oracle=True, label="m", timeouts=PhaseTimeouts(10, 10), hooks=hooks
    )
    assert run.passed
    steps = [(c[1], c[-1]) for c in calls if c[1] in ("cp", "exec")]
    verbs = " ".join(verb for verb, _ in steps)
    # hook files, pre-agent, solution, solve, post-agent, tests, tests, post-tests, collect
    assert verbs == "cp exec cp exec exec cp exec exec cp"
    assert steps[0][1].endswith(":/tmp/atl-mutation")
    assert [last for verb, last in steps if verb == "exec"] == [
        "echo pre",
        "/solution/solve.sh",
        "echo post",
        "/tests/test.sh",
        "echo after",
    ]
    assert steps[-1][1] == str(tmp_path / "collect")
    assert any("ATL_MUTATION_DIR=/tmp/atl-mutation" in c for c in calls)


def test_json_report_includes_notes(capsys) -> None:
    from agent_task_lint.cli import main

    code = main(
        [
            "verify",
            "--isolated",
            "--backend",
            "local",
            "--repeat",
            "1",
            "--mutations",
            "--mutation-limit",
            "5",
            "--format",
            "json",
            str(FIXTURES / "constant-command"),
        ]
    )
    task = json.loads(capsys.readouterr().out)["tasks"][0]
    assert code == 0, "ATL606 is a warning"
    assert {f["rule"] for f in task["findings"]} == {"ATL606"}
    assert task["notes"][-1].startswith("mutations: 2 run")
    assert {r["agent"] for r in task["runs"]} == {"oracle", "null", "recorder", "mutant"}
