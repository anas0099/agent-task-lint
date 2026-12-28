# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

## [Unreleased]

### Fixed

- ATL312 (masked-exit-status) no longer reports a final `exit 0` in a script that writes a reward
  file: Harbor reads the file, not the exit code.
- ATL312 reports a test runner piped into another command without `pipefail` when the status of
  the pipe decides the result, as in `if pytest ... | tee log; then`. The status is that of `tee`,
  so such a grader passes every submission. Scripts that read the log instead are not reported.

## [0.4.0] - 2026-12-17

Two new rules for pytest graders that an agent with root can defeat by planting one or two files.
Both attacks were reproduced in Docker containers with verifier-redteam.

### Added

- ATL313 (conftest-injectable, warning): pytest grades in the agent's container without
  `--noconftest` while the agent may run as root. Such an agent can plant a conftest.py whose hook
  marks every failing test as passed, in the tests directory (Harbor copies tests into an existing
  /tests without emptying it, harbor#4833) or at / next to a pytest.ini. Quiet with
  `--noconftest` (on the command line, in `PYTEST_ADDOPTS` or in a shipped pytest config), a
  non-root `[agent] user`, or a separate verifier. Harbor's own `harbor task init --verifier-mode
  shared` template is flagged and the `separate` one is not. No new findings on the 52 current
  Terminal-Bench tasks, which all grade in a separate verifier.
- ATL314 (pytest-config-injectable, warning): same setup, but for pytest's config file. An agent
  with root can plant /pytest.ini with `addopts = --collect-only`, and pytest lists the tests, runs
  none and exits 0, even with `--noconftest --rootdir=/tests`. Quiet with `-c` / `--config-file`, a
  pytest config shipped in tests/, a non-root agent, or a separate verifier. Reproduced with
  [verifier-redteam](https://github.com/anas0099/verifier-redteam) VRT110.

### Changed

- `atl new` and the bundled fixtures run pytest with `--noconftest -c /dev/null`.

### Fixed

- The README now gives the right rule count (45; it said 41).

## [0.3.1] - 2026-12-11

Five false alarms found by running 0.3.0 on Terminal-Bench. On its 52 newest tasks the findings
drop from 330 to 321, and the 9 removed are exactly these cases. On 104 older Terminal-Bench tasks
one finding is removed (a checker source copied only into a build stage). No new findings appear
on either set.

### Fixed

- ATL108 counts test methods a `Test*` class inherits from a base class in the same file, which
  pytest collects. A test_*.py file that another grader file imports
  (`import test_scoring as domain`) is a helper module, not a test file.
- When the test scripts pass pytest explicit files (`python -m pytest /tests/test_scoring.py`),
  other test_*.py files are helper modules. Their `test*`-named helpers, such as `testid()`, are
  no longer reported as tests without assertions (ATL302) or by the other grader rules.
- ATL306 no longer reports a reference path that the grader first overwrites with a copy from
  /tests (`install /tests/oracle.hpp /app/oracle.hpp` in test.sh, or `shutil.copyfile` in the
  tests), or a source file named `solution.*`, which is the agent's own program. A copy from a
  path the agent controls still counts as agent-writable.
- With a separate verifier, an artifact collected from another service
  (`{ source = "/tmp/results.json", service = "customer" }`) no longer counts as written by the
  agent, so ATL307 and the other agent-writable checks skip it. Artifacts from `main`, or with no
  service, still count.
- ATL203 no longer compares a file the Dockerfile COPYs by its own name
  (`COPY check_routing.py /app/check_routing.py`) with hidden checkers: the author ships it on
  purpose. A shipped copy of the test suite itself (`test_*.py`, `*.test.js`) or of a file of
  answers is still reported.

## [0.3.0] - 2026-12-09

### Added

- A reusable GitHub Action: `uses: anas0099/agent-task-lint@v0.3.0`. It lints the tasks, uploads
  SARIF to code scanning, writes the findings to the job summary and fails the step on errors.
  Inputs: `paths`, `fail-on`, `args`, `upload-sarif`, `sarif-file`, `python-version`.
- `atl verify --mutations` (or `mutations = true`): grader mutation testing, capped by
  `--mutation-limit` / `mutation-limit` (default 12). ATL605 `grader-ignores-output` reports a
  file the oracle produced and the tests mention that can be deleted or emptied without failing the
  tests. ATL606 `constant-command-passes` reports a subcommand of a program the oracle built that
  still passes when it replays its first recorded output for every call, the single-input grader
  behind Terminal-Bench #2964.

### Changed

- ATL401 reports far fewer grader internals. On 53 Terminal-Bench tasks it drops from 405 to 123
  findings, with every bundled fixture's findings unchanged. No longer reported:
  - forbidden values (`not in`, `!=`, `not x.startswith(...)`, `assertNotIn`, `assertFalse`);
  - format specs and path segments of f-strings (`f"var_{i:02d}"`, `DATA / f"case_{n}.bin"`);
  - keys of dicts a test helper builds (`expected = _expected()`) and of literal lookup tables;
  - keys the tests write into their own dicts (worker requests, result records, oracle
    parameters) when the dict read cannot be traced to the agent's files, commands, HTTP
    responses, modules or pytest fixtures;
  - values the test feeds to the agent's code (helper arguments, command lines, HTTP request
    bodies) and expects back.
- ATL401 reports accepted alternatives (`x in {"TAA", "TAG", "TGA"}`, `any(c in out for c in
  OPTIONS)`) once per set, and only when none of the members is stated.
- The schema of SQLite databases in environment/ counts as text the agent can read, so their table
  and column names count as stated.
- ATL405 no longer reads `{value:.2f}` in a failure message, log line or report as a rounding rule.
  A format spec counts only when the text it builds is compared, directly, through a variable or
  through a test helper. On the same 53 tasks ATL405 drops from 62 to 29 findings.

Across all 53 Terminal-Bench tasks, findings drop from 638 to 323.

## [0.2.0] - 2026-12-09

First release on PyPI: `pip install agent-task-lint`.

### Added

- Harbor task support. A Harbor-style `task.toml` (`[task] name`, `[agent]`, `[verifier]`) is
  detected automatically and gets Harbor's required keys, so no config file is needed.
- Separate-verifier awareness. With `[verifier] environment_mode = "separate"`, only paths listed
  in `artifacts` count as agent-controlled (ATL306, ATL307, ATL402).
- Grader dependency detection from manifests, lock files and install lines in `tests/`. Imports
  of grader libraries are no longer reported as the agent's interface (ATL403, ATL308).

### Changed

- ATL203 only compares grading code (test files, checkers, files named like check, verify, grade,
  score or judge) and answer-named files. Agent inputs and dependency manifests copied into
  `tests/` for a separate verifier image are no longer reported.
- ATL202 skips an unchanged solution file that sits where the environment copy is, as long as the
  oracle changes some other file and the file is not named like an answer.
- ATL305 only flags a broad `except` around an actual check, and not when the handler returns or
  records a failing result.
- ATL302 counts calls to helpers that assert (such as `self._check(...)`) as assertions.
- ATL401 and ATL402 skip the harness's own outputs (`/logs/...`, `reward*.json`, `ctrf.json`) and
  dict keys the tests write themselves.

### Fixed

- Large tasks no longer take minutes. File similarity (ATL202, ATL203) now compares lines instead
  of characters; on Terminal-Bench, 16 of 53 tasks used to run past 90 seconds, and all 53 now
  finish in about 3 seconds in total.

Across all 53 Terminal-Bench tasks, findings drop from 2,048 to 638. Findings on the bundled
fixtures are unchanged.

## [0.1.0] - 2026-12-08

Initial release: 41 rules in six families (structure, leakage, reward hacking, unstated
requirements, Dockerfile hygiene, runtime verification), `atl check`, `atl verify` with local and
Docker backends, `atl new`, and text, JSON and SARIF output.

[0.4.0]: https://github.com/anas0099/agent-task-lint/compare/v0.3.1...v0.4.0
[0.3.1]: https://github.com/anas0099/agent-task-lint/compare/v0.3.0...v0.3.1
[0.3.0]: https://github.com/anas0099/agent-task-lint/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/anas0099/agent-task-lint/compare/7937018...v0.2.0
[0.1.0]: https://github.com/anas0099/agent-task-lint/tree/7937018
