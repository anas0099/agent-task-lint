# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[semantic versioning](https://semver.org/).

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

[0.2.0]: https://github.com/anas0099/agent-task-lint/compare/7937018...v0.2.0
[0.1.0]: https://github.com/anas0099/agent-task-lint/tree/7937018
