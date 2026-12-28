# agent-task-lint

[![CI](https://github.com/anas0099/agent-task-lint/actions/workflows/ci.yml/badge.svg)](https://github.com/anas0099/agent-task-lint/actions/workflows/ci.yml)
![Python](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12-blue)
[![PyPI](https://img.shields.io/pypi/v/agent-task-lint)](https://pypi.org/project/agent-task-lint/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green.svg)](https://github.com/anas0099/agent-task-lint/blob/main/LICENSE)

**A linter and verifier for AI agent benchmark tasks: catch leaked answers, reward hacks,
unstated requirements and broken tasks before a model ever sees them.**

`atl check` reads a task package statically, in milliseconds and without Docker.
`atl verify` runs it: the oracle must pass, an agent that does nothing must fail, and repeated runs
must agree. Findings come out as readable text, JSON, or SARIF for GitHub code scanning.

## Why this exists

An agent benchmark is only as good as its worst tasks, and tasks break quietly. Nothing crashes
when a task is wrong. The score just stops meaning what you think it means.

- **Leaked answers.** The Dockerfile copies `tests/` into the image, a stale output file ships in
  the environment, or `.git` history still holds the fix. The agent can read the answer instead of
  working it out.
- **Reward hacks.** The grader only checks that a file exists or that the exit code is 0. It
  swallows its own assertion errors, or reads an "expected" file the agent can overwrite. Capable
  agents find these shortcuts, and a score that rewards them measures the wrong thing.
- **Unstated requirements.** The tests want `/app/output/result.json`, a key called `total_words`,
  timestamps in one exact format, or a run under half a second. The instruction says none of this,
  so capable agents fail for reasons they could not know.
- **Broken or impossible tasks.** The oracle fails, the tests are flaky, or the tests pass before
  the agent has done anything.

These are not hypothetical. Public audits of widely used coding-agent benchmarks have repeatedly
found tasks with broken tests, tests too weak to reject wrong solutions, and problem statements that
leave out details the grader depends on. Maintainers have answered by publishing human-validated
subsets. Reviewers miss these problems because each one is easy to overlook in a single task and
tedious to check across hundreds. That is a job for a linter.

## Features

- **45 rules in six families**: structure, leakage, reward hacking, unstated requirements,
  Dockerfile hygiene, and runtime verification. Each finding has an id, a severity, a file and line
  where possible, and a fix hint.
- **Grader-aware analysis.** Python test files are parsed with `ast`. A small constant folder turns
  `Path(os.environ.get("ATL_WORKDIR", "/app")) / "out.json"` back into `/app/out.json`, so rules see
  the paths, keys, formats and limits a grader really checks.
- **Runtime verification** with a `local` backend (temp directories and subprocesses, no
  containers) and a `docker` backend (build once, fresh container per run, tests copied in only
  after the agent phase).
- **Three output formats**: colored text on a TTY, JSON, and SARIF 2.1.0 for GitHub code scanning.
- **Configurable**: `atl.toml` or `[tool.atl]` in `pyproject.toml`. Select or ignore rules by id or
  prefix, override severities, change the task layout, and silence one line with
  `# atl: ignore[ATL401]`.
- **No runtime dependencies** beyond the standard library (`tomli` on Python 3.10 only).
- **`atl new`** scaffolds a minimal task that already passes `check` and `verify`, so authors start
  from a working baseline.

## Quickstart

```bash
pip install agent-task-lint

atl check path/to/task                    # one task
atl check tasks/                          # every task under a folder
atl check tasks/ --format sarif -o atl.sarif
atl verify --backend docker path/to/task  # oracle x3, null agent x1
atl verify --backend local path/to/task   # same, without containers
atl verify --mutations path/to/task       # also check the grader notices broken outputs
atl rules                                 # the rule catalog
atl new my-task                           # scaffold a task that passes all checks
```

Exit codes: `0` nothing at or above `--fail-on` (default `error`), `1` findings at or above it,
`2` usage, configuration or discovery errors.

### Task package layout

The default layout is the one used by several containerized agent benchmarks. Every path is
configurable.

```text
my-task/
├── instruction.md        # what the agent is told
├── task.toml             # id, difficulty, timeouts, metadata
├── environment/          # what the agent gets
│   ├── Dockerfile
│   └── ...               # files baked into the image
├── tests/                # hidden grader, copied in after the agent finishes
│   ├── test.sh           # optional entry point
│   └── test_outputs.py   # pytest tests
└── solution/
    └── solve.sh          # the oracle
```

**Harbor tasks.** `atl` recognizes a Harbor-style `task.toml` (a `[task] name` plus `[agent]` or
`[verifier]` tables, no top-level `id`) and adjusts without any configuration:

- `required-keys` defaults to `task.name`, `agent.timeout_sec` and `verifier.timeout_sec`.
- With `[verifier] environment_mode = "separate"` and an `artifacts = [...]` list, only the
  artifacts reach the grader. Paths under them are agent-writable; everything else (for example
  `/tmp/...` inside the verifier image) is not, and a declared artifact is treated as the agent's
  deliverable rather than a reference file.
- Packages the grader installs for itself (`tests/pyproject.toml`, requirements and lock files,
  `pip install` / `uvx --with` lines in `tests/Dockerfile` and `tests/*.sh`) are grader
  dependencies, not agent code.
- The harness's own files (`/logs/...`, `reward.json`, `reward-details.json`, `ctrf.json`) and the
  code that writes them are not treated as requirements on the agent.

## Example output

Real output from the fixtures bundled in [`tests/fixtures/`](https://github.com/anas0099/agent-task-lint/tree/main/tests/fixtures). Each broken fixture
plants specific problems; `clean-task` passes everything.

```text
$ atl check tests/fixtures/leaky-dockerfile
tests/fixtures/leaky-dockerfile/environment/Dockerfile:6:1: error   ATL201 COPY tests/ puts hidden grading material (tests) into the agent's image
    hint: Keep tests/ and solution/ out of the image; the harness should copy tests in only after the agent finishes.
tests/fixtures/leaky-dockerfile/environment/Dockerfile:7:1: error   ATL201 COPY solution/solve.sh puts hidden grading material (solution) into the agent's image
    hint: Keep tests/ and solution/ out of the image; the harness should copy tests in only after the agent finishes.
tests/fixtures/leaky-dockerfile/environment/notes/release-notes.md:4: warning ATL204 environment/notes/release-notes.md contains '7aa163eeb1941039feab4...', which tests/test_outputs.py:11 expects as an answer
    hint: Delete or regenerate the file so the expected value is not present, or state the value in instruction.md if it is meant to be given.
tests/fixtures/leaky-dockerfile/environment/solution/solve.sh: warning ATL206 environment/solution/solve.sh looks like an answer file ('solution')
    hint: Delete the file, or rename it if it is a legitimate input.
tests/fixtures/leaky-dockerfile/environment/solution/solve.sh:1: error   ATL202 environment/solution/solve.sh is identical to the oracle script solution/solve.sh
    hint: Remove the file from environment/, or make the environment hold the broken starting state rather than the fixed one.
tests/fixtures/leaky-dockerfile/environment/tests/test_outputs.py:1: error   ATL203 environment/tests/test_outputs.py is identical to the hidden test file tests/test_outputs.py
    hint: Remove the copy from environment/. Ship separate, smaller public examples if the agent needs them.
tests/fixtures/leaky-dockerfile/environment/tests/test_outputs.py:11: warning ATL204 environment/tests/test_outputs.py contains '7aa163eeb1941039feab4...', which tests/test_outputs.py:11 expects as an answer
    hint: Delete or regenerate the file so the expected value is not present, or state the value in instruction.md if it is meant to be given.
Found 7 problems (4 errors, 3 warnings) in 1 of 1 task.
```

The oracle of `unstated-literal` passes, but the grader checks a dozen things the instruction never
mentions:

```text
$ atl check tests/fixtures/unstated-literal --no-hints
tests/fixtures/unstated-literal/tests/test_outputs.py:16:10: warning ATL402 tests use the path '/app/output/word_counts.json', which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:17:10: warning ATL402 tests use the path '/app/wordcount.py', which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:25:26: warning ATL401 tests check the key 'per_line', which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:29:26: warning ATL401 tests check the key 'mean_words', which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:29:57: info    ATL405 tests enforce rounding to 2 decimal places, which instruction.md never states
tests/fixtures/unstated-literal/tests/test_outputs.py:33:27: warning ATL401 tests check the key 'generated_at', which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:34:25: warning ATL404 tests enforce the regex format `\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z`, but instruction.md shows no example of it
tests/fixtures/unstated-literal/tests/test_outputs.py:39:39: warning ATL403 tests pass the flag '--json' to the agent's program, which instruction.md never mentions
tests/fixtures/unstated-literal/tests/test_outputs.py:46:5: warning ATL308 grader imports `wordcount` from the agent's workspace
tests/fixtures/unstated-literal/tests/test_outputs.py:46:5: warning ATL403 tests import the module `wordcount`, which instruction.md never names
tests/fixtures/unstated-literal/tests/test_outputs.py:46:5: warning ATL403 tests use `count_words` (imported from `wordcount`), which instruction.md never names
tests/fixtures/unstated-literal/tests/test_outputs.py:54:42: info    ATL405 tests enforce a time limit of 0.5s, which instruction.md never states
Found 12 problems (10 warnings, 2 info) in 1 of 1 task.
```

Some breakage only shows up at runtime. `null-agent-passes` is clean to every static rule: its
environment already contains a working `stats.py`, because the author fixed the bug while writing
the oracle and never put it back. Verification catches it:

```text
$ atl verify --backend local tests/fixtures/null-agent-passes
tests/fixtures/null-agent-passes (null-agent-passes)
  oracle 1/3     pass  (expect pass, 0.20s)
  oracle 2/3     pass  (expect pass, 0.15s)
  oracle 3/3     pass  (expect pass, 0.16s)
  null agent     pass  (expect fail, 0.14s)
    | .                                                                        [100%]
    | 1 passed in 0.03s
tests/fixtures/null-agent-passes/tests/test.sh: error   ATL602 tests pass on the untouched environment (null agent)
    hint: Make sure the environment holds the unsolved state and the tests detect it.
Found 1 problem (1 error) in 1 of 1 task.
```

Across all bundled fixtures: `Found 41 problems (14 errors, 24 warnings, 3 info) in 5 of 8 tasks.`

## How it works

```mermaid
flowchart LR
    subgraph pkg [Task package]
        I[instruction.md]
        C[task.toml]
        E[environment/]
        T[tests/]
        S[solution/]
    end
    pkg --> X[TaskContext<br/>cached views]
    X --> D[Dockerfile parser]
    X --> SH[Shell analyzer]
    X --> PY[Python AST<br/>checks and literals]
    X --> K[Corpus<br/>what the agent can read]
    D --> R{{Static rules<br/>ATL1xx to ATL5xx}}
    SH --> R
    PY --> R
    K --> R
    pkg --> V[atl verify]
    V --> B[(local or docker<br/>backend)]
    B --> O[oracle x N]
    B --> N[null agent]
    O --> RT{{Runtime rules<br/>ATL6xx}}
    N --> RT
    R --> F[Findings]
    RT --> F
    F --> CF[config, severity overrides,<br/>inline suppressions]
    CF --> OUT[text / JSON / SARIF]
```

1. **Load.** `TaskContext` wraps one task directory and lazily computes what rules need: the parsed
   `task.toml`, Dockerfile instructions, test modules, solution artifacts (including files `solve.sh`
   writes with heredocs), and a corpus of everything the agent can read.
2. **Analyze.** The Python analyzer buckets every assertion as trivial, existence-only, exit-code-only
   or content, notes assertions neutralized by a broad `except` (a handler that returns a failing
   verdict or records the failure does not neutralize), and extracts the literals a grader checks:
   strings and keys, paths, imported names, CLI flags, regex and strftime formats, and numeric
   limits (tolerances, rounding, exit codes, time limits). Keys the tests write into their own dicts,
   keys read from grader fixtures in tests/, and harness reporting code are left out. So is the
   grader talking to itself: keys of dicts a test helper builds (`expected = _expected()`), keys of
   lookup tables, and keys the tests put into their own messages (worker requests, result records)
   when the dict being read cannot be traced to the agent's files, commands, services or pytest
   fixtures. Prohibitions (`not in`, `!=`, `assertNotIn`) are not requirements, values the test
   feeds to the agent's code and expects back are not unstated, and the members of
   `x in {"TAA", "TAG", "TGA"}` are alternatives, reported once and only if none is stated.
   A format spec such as `{ratio:.2f}` is a rounding rule only when the text it builds is compared;
   in a failure message or a log line it is not.
3. **Check.** Each rule is a plain function that yields hits. The engine applies selection, severity
   overrides and inline suppressions, then sorts findings by file and line.
4. **Verify (optional).** A backend builds a fresh environment per run, runs the oracle `N` times
   and a null agent once, and maps the outcomes to `ATL601` to `ATL604`.
5. **Report.** Text for humans, JSON for scripts, SARIF for code scanning.

## Rule catalog

Severities: **error** means the task is invalid as shipped. **warning** means a likely problem
that needs a human look. **info** marks a candidate worth reviewing. Rules with ids `ATL6xx` come
from `atl verify`; everything else comes from `atl check`.

<!-- rules:start -->
**Structure**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL101` | error | **missing-required-file**: A required part of the package is missing: instruction, task.toml, environment, Dockerfile, tests or the oracle solution. | A harness cannot build, run or grade an incomplete task, and a task without an oracle cannot be shown to be solvable. |
| `ATL102` | error | **invalid-task-config**: task.toml is not valid TOML. | Harnesses read timeouts and metadata from task.toml; a parse error usually means the task is skipped or run with defaults nobody chose. |
| `ATL103` | error | **missing-config-key**: task.toml lacks a required key (by default id, difficulty and the agent and verifier timeouts; for Harbor tasks task.name and the two timeouts). | Missing timeouts fall back to harness defaults, which silently changes how hard the task is; missing ids break result tracking. |
| `ATL104` | warning | **invalid-difficulty**: The difficulty label is not one of the allowed values. | Free-form difficulty labels make per-difficulty reporting meaningless. |
| `ATL105` | warning | **bad-timeout**: A timeout is not a positive number or falls outside the configured bounds. | Zero, negative or absurd timeouts either fail every run or let a hung agent burn hours of compute. |
| `ATL106` | warning | **thin-instruction**: instruction.md is empty or shorter than the configured minimum word count. | A one-line prompt almost always leaves out paths, formats and edge cases the grader checks. |
| `ATL107` | warning | **placeholder-text**: Placeholder text such as TODO, TBD, FIXME or lorem ipsum in the instruction or task.toml. | Placeholders are a sign the task was published before it was finished. |
| `ATL108` | error | **tests-not-collectable**: A grader test file has a syntax error or defines no test functions. | pytest reports zero collected tests as a failure in some harnesses and as a pass in others; either way the task is not being graded. Inherited test methods count, and a test_*.py file that another grader file imports, or that the test script does not hand to pytest, is a helper module. |

**Leakage**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL201` | error | **dockerfile-copies-hidden-files**: The Dockerfile COPYs or ADDs the tests or solution directory (or the whole task directory) into the agent's image. | Anything baked into the image is readable by the agent. A copied test file hands over the expected outputs; a copied oracle hands over the answer. |
| `ATL202` | error | **environment-contains-solution**: A file in the environment is identical or near-identical to the oracle script, a file in solution/, or a file that solve.sh writes with a heredoc. | If the answer is already on disk the agent can copy it, and a null agent may pass outright. A solution file identical to the environment file at the same place is the oracle carrying a file it does not change; that is only reported when the oracle changes nothing at all (the environment already holds the fix) or the file is named like an answer. |
| `ATL203` | error | **environment-contains-tests**: A file in the environment is identical or near-identical to a hidden test file that grades (test code, checkers) or holds expected answers. | Visible copies of the grader reveal exactly which outputs are checked, which invites special-casing instead of solving. Data, assets, dependency manifests and copies of the agent's starting code that tests/ keeps for a separate verifier image are inputs the agent already has, so they are not compared. Neither is a checker the Dockerfile COPYs by its own name, which the author ships on purpose; a copy of the test suite itself or of a file of answers is reported even then. |
| `ATL204` | warning | **expected-answer-in-environment**: An answer-like literal the tests expect (a hash, token or precise number) appears in a file the agent can read. | Precise expected values have no business in the agent's inputs; finding one there usually means a stale output or notes file leaked the answer. |
| `ATL205` | error | **git-history-in-environment**: The environment contains a .git directory or file. | Git history can hold the original, fixed version of the code or the commit that introduced the planted bug. `git log -p` is an answer key. |
| `ATL206` | warning | **suspicious-filename-in-environment**: A file or folder in the environment is named like an answer: solve.sh, solution.py, expected_output.txt, answers.json, golden/... | Files named like answers usually are answers, left behind while authoring the task. |

**Reward hacking**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL301` | error | **trivial-assertion**: An assertion that can never fail: `assert True`, `assert (x, 'msg')`, `assert x == x`, `self.assertTrue(1)`. | A test built on a tautology passes for every agent, including one that does nothing. |
| `ATL302` | warning | **test-without-assertion**: A test function contains no assertion, pytest.raises, checking helper or check=True subprocess call. | Such a test only fails if something raises. It usually passes for any output, including an empty one. |
| `ATL303` | error | **existence-only-tests**: Every effective check in the suite only tests that files exist or are non-empty. | `touch output.json` satisfies a grader that never reads the file. |
| `ATL304` | error | **exit-code-only-tests**: Every effective check in the suite only tests exit codes or HTTP status codes (optionally plus file existence). | `exit 0`, or a server that always answers 200, satisfies a grader that never looks at the output. |
| `ATL305` | error | **swallowed-failure**: A broad `except` (bare, Exception, BaseException, AssertionError) or `contextlib.suppress(...)` that hides failures inside the grader. | Assertions inside the block can never fail the test, so the check is silently disabled. |
| `ATL306` | error | **expected-from-agent-writable-path**: The grader reads an expected/golden/reference file from a location the agent can write, such as /app or a relative path. | The agent can overwrite the reference with its own output and make any comparison pass. A path the grader first overwrites with a copy from /tests (`cp`, `install` or `shutil.copy*`) is safe, and a source file named `solution.*` is the agent's own program, not a reference. |
| `ATL307` | warning | **self-reported-verdict**: The grader reads a results/score/status file from an agent-writable path and asserts on a pass-like value in it. | The agent can write `{"passed": true}` itself. The grader is trusting a self-reported verdict. An artifact collected from another service than the agent's (`service = "customer"`) is written by that service, not by the agent. |
| `ATL308` | warning | **imports-agent-code**: The grader imports a module from the agent's workspace (a module that exists in environment/ or that the tests do not ship). | Importing agent code runs it inside the grader process. The agent can stub the function to return the expected values or patch the test helpers it imports. |
| `ATL309` | warning | **network-in-grader**: The grader fetches from a non-local host (requests/urllib/httpx calls, or curl, wget and git clone in test scripts). | Network-dependent grading is flaky, can change after publication, and can be influenced by whoever controls the remote endpoint. |
| `ATL310` | warning | **unseeded-randomness**: The grader draws random values (random, numpy.random) without seeding. | Unseeded graders give different verdicts on identical submissions, so pass rates measure luck as well as skill. |
| `ATL311` | warning | **skipped-grader-test**: A grader test is skipped or expected to fail (skip/skipif/xfail markers, pytest.skip, pytest.importorskip). | Skipped tests count as not failing. `importorskip` is worse: deleting the module the test needs turns a failure into a skip. |
| `ATL312` | error | **masked-exit-status**: The test script discards the test runner's exit status (`pytest \|\| true`, `; exit 0`, `pytest \| tee log` without `pipefail`, or a final `exit 0` without `set -e` in a script that writes no reward file). | The verdict comes from the exit status of the tests. If that is always 0, every submission passes. |
| `ATL313` | warning | **conftest-injectable**: pytest grades in the agent's container without `--noconftest`, while the agent may run as root. | pytest loads every conftest.py from the test directory up to its rootdir. An agent with root can plant one in the tests directory, or at / next to a pytest.ini, whose hook marks every failing test as passed. Harbor copies the tests into an existing /tests without emptying it (harbor#4833), so a planted /tests/conftest.py survives unless the task ships its own. |
| `ATL314` | warning | **pytest-config-injectable**: pytest grades in the agent's container without a fixed config file, while the agent may run as root. | pytest reads the first config file it finds from the tests directory upwards. An agent with root can create /pytest.ini with `addopts = --collect-only`: pytest then lists the tests, runs none of them and exits 0. `--noconftest` and `--rootdir` do not stop it. |

**Unstated requirements**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL401` | warning | **unstated-string**: A string the tests compare against, or a dictionary/JSON key they read, never appears in the instruction or the agent's files. | If the grader wants the key `total_words` or the text `OK: 3 files`, an agent that writes `word_count` or `3 files OK` fails for reasons it could not know. |
| `ATL402` | warning | **unstated-path**: A file path the tests read, write or check is never mentioned in the instruction and does not exist in the environment. | Graders that look for /app/output/result.json fail every agent that wrote /app/result.json as instructed. |
| `ATL403` | warning | **unstated-interface**: A module, function, class or CLI flag the tests call on the agent's code is never named in the instruction or the agent's files. | An agent cannot guess that the grader imports `count_words` from `wordcount` or passes `--json`. |
| `ATL404` | warning | **unstated-format**: A regex or strftime/strptime format the tests enforce has no matching example or description in the instruction. | Format checks are where correct-but-different answers die: `2026-01-31` versus `01/31/2026`, `3.50` versus `3.5`. |
| `ATL405` | info | **unstated-numeric-limit**: A tolerance, rounding precision, exit code, HTTP status or time limit the tests enforce is not stated in the instruction. | Hidden precision and performance limits turn correct solutions into failures and make results depend on the hardware the grader runs on. |

**Dockerfile hygiene**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL501` | warning | **unpinned-base-image**: A FROM line uses no tag or the `latest` tag (and no digest). | The image changes under you. A task that passed its oracle last month can break, or get easier, without a single file changing. |
| `ATL502` | info | **unpinned-apt-packages**: apt-get/apt install without `package=version` pins. | Unpinned system packages drift with the distribution mirror, so rebuilding the image later can change tool behavior. |
| `ATL503` | warning | **unpinned-pip-packages**: pip install (in the Dockerfile, a requirements file it uses, or a test script) without `==` pins. | A new release of a dependency can break the oracle or the grader overnight; unpinned grader dependencies are a common cause of tasks that silently rot. |
| `ATL504` | error | **secret-in-image**: ENV or ARG that looks like a credential (by name or by token format). | ENV values and build args are stored in image layers and history. Anyone, including the agent, can read them with `env` or `docker history`. |
| `ATL505` | error | **tests-run-at-build**: A RUN step executes pytest, the test script or the oracle while building the agent's image. | Running the grader at build time means the tests (and often their expected outputs) are inside the image; running the oracle means the solved state ships to the agent. |
| `ATL506` | warning | **unverified-remote-content**: ADD of a remote URL without --checksum, or curl/wget piped into a shell. | Remote content can change or disappear, so the environment is neither reproducible nor auditable. |

**Verification (runtime)**

| ID | Severity | What it catches | Why it matters |
| --- | --- | --- | --- |
| `ATL601` | error | **oracle-fails**: The oracle solution does not pass the tests (or solve.sh itself fails or times out). | If the reference solution fails, the task is broken or impossible, and every model score on it is noise. |
| `ATL602` | error | **null-agent-passes**: The tests pass on the untouched environment, before any agent action. | A task that is already solved measures nothing. Typical causes: the bug was never planted, a stale output file ships in the image, or the tests check too little. |
| `ATL603` | error | **flaky-tests**: Repeated oracle runs disagree: some pass, some fail. | Flaky graders make pass rates depend on luck, timing or leftover state rather than on the agent. |
| `ATL604` | error | **verification-error**: Verification could not run: backend unavailable, image build failure, or missing oracle or tests. | An unverifiable task should be treated as unverified, not as passing. |
| `ATL605` | warning | **grader-ignores-output**: With `--mutations`: the tests still pass after a file the oracle produced, and the tests mention, is deleted or emptied. | If removing the agent's output does not change the verdict, the grader is not checking it, and an agent can score without producing it. |
| `ATL606` | warning | **constant-command-passes**: With `--mutations`: the tests still pass when a program the oracle built returns the output of its first call, for one subcommand, on every call. | A grader that calls a command once, or always with the same input, accepts a hardcoded implementation that ignores its input, for example one that prints the example from the task's schema. |
<!-- rules:end -->

## Configuration

Put an `atl.toml` next to your tasks, or a `[tool.atl]` table in `pyproject.toml`. Discovery walks
up from the first path you check. Pass `--config FILE` to pick one, or `--isolated` to ignore them.
Keys accept dashes or underscores.

```toml
# atl.toml
ignore = ["ATL502"]               # ids or prefixes; "ATL4" means the whole family
# select = ["ATL2", "ATL3"]       # run only these
fail-on = "error"                 # error | warning | info | never

agent-workdir = "/app"            # where the agent works inside the container
agent-writable-paths = ["/app", "/tmp", "/workspace"]
# required-keys defaults to ["id", "difficulty", "agent.timeout_sec", "verifier.timeout_sec"],
# or ["task.name", "agent.timeout_sec", "verifier.timeout_sec"] for Harbor tasks.
required-keys = ["id", "difficulty", "agent.timeout_sec", "verifier.timeout_sec"]
difficulties = ["easy", "medium", "hard"]
timeout-min-sec = 10
timeout-max-sec = 86400
min-instruction-words = 25
similarity-threshold = 0.9        # near-identical file detection
search-environment = true         # values in environment files count as stated
require-dockerfile = true
mutations = false                 # atl verify: also run grader mutations (ATL605, ATL606)
mutation-limit = 12               # at most this many mutation runs per task

[severity]
ATL308 = "info"
ATL405 = "warning"

[layout]
instruction = "instruction.md"
task-config = "task.toml"
environment = "environment"
dockerfile = "environment/Dockerfile"
docker-context = "environment"
tests = "tests"
test-script = "tests/test.sh"
solution = "solution"
solve-script = "solution/solve.sh"
```

**Inline suppressions** apply to one line, or to the next line when the comment stands alone
(Dockerfiles do not allow trailing comments):

```python
RUN_COUNTER = STATE_DIR / "atl-flaky-fixture.txt"  # atl: ignore[ATL402]
```

```dockerfile
# atl: ignore[ATL501]
FROM python
```

Use `# atl: ignore-file[ATL308]` to silence a rule for a whole file and
`<!-- atl: ignore[ATL107] -->` in Markdown.

## Runtime verification

`atl verify` answers three questions for every task, and a fourth with `--mutations`:

| Rule | Question | How |
| --- | --- | --- |
| `ATL601` | Does the oracle pass? | run `solve.sh`, then the tests, in a fresh environment |
| `ATL602` | Does doing nothing fail? | run the tests on the untouched environment |
| `ATL603` | Is the verdict stable? | repeat the oracle run (`--repeat`, default 3) |
| `ATL604` | Could we even tell? | backend unavailable, build failed, oracle or tests missing |
| `ATL605` `ATL606` | Does the grader notice broken work? | `--mutations`: break one oracle output or command per run (see below) |

The **docker** backend builds the image once per task, then for each run starts a container, copies
in `solution/` and runs `solve.sh` (oracle runs only), copies in `tests/` and runs `tests/test.sh`
(or `pytest /tests`), and removes the container. Tests never exist in the container during the agent
phase.

The **local** backend copies `environment/` into a temporary workspace for every run and runs the
same steps with subprocesses. It suits tasks that only need files and a Python toolchain, and it is
what this project's own test suite uses. Both backends export the same variables, so one task works
under either:

| Variable | local backend | docker backend |
| --- | --- | --- |
| `ATL_WORKDIR` | temporary workspace | `agent-workdir` (default `/app`) |
| `ATL_TESTS_DIR` | temporary copy of `tests/` | `/tests` |
| `ATL_SOLUTION_DIR` | temporary copy of `solution/` | `/solution` |

```python
WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
```

Phase timeouts come from `agent.timeout_sec` and `verifier.timeout_sec` in `task.toml`, or
`--timeout` for both.

### Grader mutations

A grader can pass the oracle and fail the null agent and still not check the work. `atl verify
--mutations` (or `mutations = true` in config) asks a fourth question: does breaking what the
oracle produced make the tests fail? It is off by default because it costs extra runs.

| Rule | Mutation | Reported when |
| --- | --- | --- |
| `ATL605` | delete, then empty (0 bytes), each file the oracle created or changed that the tests mention by name (or that is a declared `artifacts` path) | the tests still pass and the file is still missing or empty after them |
| `ATL606` | replace a program the oracle built and the tests run, one subcommand at a time, with a stub that replays the first recorded call (same stdout, exit code and written `--out` files) for every call of that subcommand | the tests still pass |

How it works: one extra oracle run (`mutation: record`) snapshots the workspace before and after
`solve.sh` and wraps every new executable the tests name with a recorder that logs each call's
arguments, stdout, exit code and the files it wrote among its arguments. Each mutation is then a
fresh oracle run with one change applied between `solve.sh` and the tests. The helper that does
this inside the environment is a single standard-library Python script, so the image needs
`python3`.

ATL606 is aimed at the single-input grader: when the tests call `tool audit` once, a `tool audit`
that prints the example from the instructions passes, and so does the replay stub. When the tests
call a subcommand on several inputs with different expected results, replaying the first answer
fails and nothing is reported. Calls with no arguments besides the subcommand (`tool version`) are
not replayed.

Cost: one record run plus one run per mutation, capped by `--mutation-limit` (default 12); replays
run first, then deletes, then empties. Mutations only run when every oracle run passed and the null
agent failed. The text report lists each mutation run with its duration and a summary note.

Limitations: only programs the tests execute directly (by path or `$PATH`, not `python tool.py`)
and files in the agent's working directory are mutated; a stub cannot replay files written to
paths that are not in its arguments; a subcommand is a bare first argument such as `audit`, so
programs with global options before the subcommand are replayed as a whole. A surviving mutation
is a strong hint, not proof: a file that genuinely does not matter, or a command that should give
the same answer for every input the tests use, also survives.

> **Note:** the local backend runs `solve.sh` and the tests directly on your machine, with your
> user's permissions. Use it for tasks you trust; use the docker backend for everything else.

## CI integration

### GitHub Action

```yaml
# .github/workflows/task-lint.yml
name: Task lint
on: [push, pull_request]

permissions:
  contents: read
  security-events: write   # to upload findings to code scanning

jobs:
  atl:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
      - uses: anas0099/agent-task-lint@v0.4.0
        with:
          paths: tasks/
```

The action lints the tasks, uploads the findings to code scanning (so they show up as alerts and
inline annotations on pull requests), writes them to the job summary, and fails the step on any
error. Task-level findings, such as a missing `solve.sh`, are anchored to the task's `task.toml`.
The `@v0.4.0` tag pins the linter version as well as the action.

| Input | Default | Meaning |
| --- | --- | --- |
| `paths` | `.` | Task folders, or folders of tasks, separated by spaces |
| `fail-on` | `error` | Lowest severity that fails the step: `error`, `warning`, `info` or `never` |
| `args` | | Extra `atl check` arguments, such as `--config atl.toml` or `--ignore ATL405` |
| `upload-sarif` | `true` | Upload to code scanning; needs `security-events: write`. Set `false` on forks without it |
| `sarif-file` | `atl.sarif` | Where to write the SARIF report (also the `sarif-file` output) |
| `python-version` | `3.12` | Python that runs the linter; later steps keep their own Python |

To run the linter without the action, install it and call it directly:

```yaml
      - run: pip install agent-task-lint==0.4.0
      - run: atl check tasks/ --format sarif --output atl.sarif --fail-on never
      - uses: github/codeql-action/upload-sarif@v4
        with:
          sarif_file: atl.sarif
          category: agent-task-lint
      - run: atl check tasks/ --no-hints
```

### pre-commit

```yaml
# .pre-commit-config.yaml
repos:
  - repo: https://github.com/anas0099/agent-task-lint
    rev: <tag or commit sha>
    hooks:
      - id: agent-task-lint
        args: [tasks/]
```

## Design decisions

- **Static first, runtime optional.** Static checks run in milliseconds with no Docker, so they fit
  in pre-commit and on every pull request. Runtime verification catches what static analysis cannot,
  such as an environment that already holds the fix. The bundled `null-agent-passes` fixture shows
  exactly that gap.
- **Precision over recall.** A linter that cries wolf gets disabled. "Stated" is matched
  generously: case-insensitively, against the instruction and the files the agent can read
  (including the schema of SQLite databases it is given), and with a matching example counted as
  stating a format. Small numbers only count as stated when
  their context is there too ("exit with status 3", "two decimal places").
- **Specs and answers are different things.** An expected hash or a precise number is an answer.
  It must not be stated, and it must not leak. Keys, paths, flags and formats are specifications,
  and they must be stated. The extractor separates the two, so the unstated-requirement rules do not
  demand that you print the answer in the prompt.
- **Judge the suite, not the test.** `assert path.exists()` is fine next to a content check. The
  existence-only and exit-code-only rules fire only when no effective content check exists anywhere
  in the suite, and assertions inside a swallowing `try` or a skipped test do not count.
- **Patches are not leaks.** An oracle that rewrites `stats.py` produces something close to the
  `stats.py` in the environment. Near-identical files at the same path are exempt; an identical file
  means the fix is already there.
- **Plain functions, generated docs.** Rules are functions registered with a decorator. The table
  above is generated by `atl rules --format markdown`, and a test fails if it drifts or if a rule
  lacks a positive and a negative test case.
- **Standard formats.** SARIF 2.1.0 because code scanning, editors and dashboards already speak it;
  JSON for everything else.
- **No network, no model calls.** Everything runs offline and deterministically, which matters for
  a tool meant to make evaluation more trustworthy.

## Adding a rule

1. Pick the family and the next free id (`ATL1xx` structure, `ATL2xx` leakage, `ATL3xx` reward
   hacking, `ATL4xx` unstated requirements, `ATL5xx` Dockerfile, `ATL6xx` runtime).
2. Write a check in `src/agent_task_lint/rules/<family>.py`. It receives a `TaskContext` and yields
   `Hit`s. Use the cached views instead of re-reading files: `ctx.dockerfile`, `ctx.python_modules`,
   `ctx.literals`, `ctx.corpus`, `ctx.environment_text_files`, `ctx.solution_artifacts`.

   ```python
   @rule(
       "ATL207",
       "env-file-in-environment",
       Severity.WARNING,
       Family.LEAKAGE,
       summary="A .env file ships in the environment.",
       rationale="Dotenv files often hold credentials or configuration the agent should not see.",
       hint="Remove it, or inject the values at run time.",
   )
   def env_file_in_environment(ctx: TaskContext) -> Iterator[Hit]:
       for path in ctx.environment_files:
           if path.name == ".env":
               yield Hit(f"{ctx.rel(path)} is visible to the agent", path)
   ```

3. Add a `RuleCase` with a positive and a negative example to `tests/test_rules_<family>.py`. The
   catalog test fails until every rule has both.
4. Regenerate the table with `atl rules --format markdown` and paste it between the
   `rules:start` and `rules:end` markers in this README.
5. Run `ruff check . && ruff format --check . && pytest`.

## Limitations

- The checks are heuristics. They are tuned to stay quiet on idiomatic tasks, but they can miss
  things, and they can flag a deliberate choice. That is what severities and suppressions are for.
- ATL202 does not report a solution file that is identical to the environment file at the same
  place when the oracle changes some other file, so an environment that already holds the fix for
  one of several files is missed. `atl verify` (null agent) is the backstop for that case.
- ATL203 compares only hidden grading logic (test code, checkers) and answer-named files. A data
  file in tests/ that holds expected outputs under a neutral name is left to ATL204.
- Which test_*.py files are test modules is read from the pytest calls in the test scripts. When
  they pass pytest explicit files, any other test_*.py file counts as a helper module. A pytest
  call atl cannot read (inside `bash -c "..."` or `pytest.main()` in Python) leaves every
  test_*.py file counted as a test module.
- ATL401 skips keys that the tests themselves write into dicts when the dict being read has no
  traceable link to the agent (no file outside tests/, command, HTTP call, agent module or pytest
  fixture on its path). A grader that hands the agent's output to a helper through a dispatch
  table or a callback loses that link, so a key it reads there is not reported. Forbidden values
  (`assert "Traceback" not in out`) are not reported either, even when the instruction should say
  what must never appear.
- Grader analysis understands Python tests (pytest and unittest) and shell entry points. Graders in
  other languages only get the language-agnostic rules.
- The local backend approximates a container. It copies the whole `environment/` directory rather
  than interpreting `COPY` instructions, and it uses the host toolchain.
- The Docker backend is unit-tested with a fake `docker` runner that checks the exact command
  sequence, and has been run by hand against a local daemon. This project's CI does not run Docker.

## Roadmap

- Finer grader mutations: change values inside output files, not only delete or empty them.
- Per-task overrides in `task.toml` and per-path ignores in `atl.toml`.
- Grader analysis for JavaScript and Go test files.
- Parallel verification and image caching across runs.
- Autofixes for mechanical findings (pin a version, add `set -e`).

## Development

```bash
git clone https://github.com/anas0099/agent-task-lint
cd agent-task-lint
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"
ruff check . && ruff format --check . && pytest
```

The test suite runs offline, needs no Docker, and finishes in a few seconds.

## License

[MIT](https://github.com/anas0099/agent-task-lint/blob/main/LICENSE) © 2026 Anas Ansari
