# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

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

[0.3.0]: https://github.com/anas0099/agent-task-lint/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/anas0099/agent-task-lint/compare/7937018...v0.2.0
[0.1.0]: https://github.com/anas0099/agent-task-lint/tree/7937018
