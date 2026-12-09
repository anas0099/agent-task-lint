"""Command line interface: ``atl check``, ``atl verify``, ``atl rules`` and ``atl new``.

Exit codes: 0 when nothing reaches the ``--fail-on`` threshold, 1 when something
does, 2 for usage, configuration or discovery errors.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import TextIO

from agent_task_lint import __version__
from agent_task_lint.config import (
    ConfigError,
    Settings,
    parse_fail_on,
    parse_rule_codes,
    resolve_settings,
)
from agent_task_lint.engine import (
    DiscoveryError,
    RuleCrash,
    discover_tasks,
    lint_paths,
    should_fail,
)
from agent_task_lint.model import Family, TaskResult
from agent_task_lint.registry import Rule, all_rules
from agent_task_lint.report import FORMATS, render_json, render_sarif, render_text
from agent_task_lint.scaffold import ScaffoldError, create_task

EXIT_OK = 0
EXIT_FINDINGS = 1
EXIT_USAGE = 2


def _add_output_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--format", choices=FORMATS, default="text", help="output format")
    parser.add_argument("-o", "--output", type=Path, help="write the report to a file")
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="colorize text output (auto: only on a TTY, honoring NO_COLOR)",
    )
    parser.add_argument("--no-hints", action="store_true", help="hide fix hints in text output")


def _add_config_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, help="path to atl.toml or pyproject.toml")
    parser.add_argument(
        "--isolated", action="store_true", help="ignore discovered configuration files"
    )
    parser.add_argument("--select", help="only run these rules (comma separated ids or prefixes)")
    parser.add_argument("--ignore", help="skip these rules (comma separated ids or prefixes)")
    parser.add_argument(
        "--fail-on",
        help="lowest severity that makes the exit code 1: error (default), warning, info, never",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="atl",
        description="Lint and verify AI agent benchmark tasks.",
    )
    parser.add_argument("--version", action="version", version=f"agent-task-lint {__version__}")
    sub = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    check = sub.add_parser("check", help="statically lint one task or a folder of tasks")
    check.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    _add_output_options(check)
    _add_config_options(check)

    verify = sub.add_parser("verify", help="run the oracle and a null agent against the tests")
    verify.add_argument("paths", nargs="+", type=Path, metavar="PATH")
    verify.add_argument("--backend", choices=("local", "docker"), default="docker")
    verify.add_argument("--repeat", type=int, default=3, help="oracle runs (flakiness check)")
    verify.add_argument("--no-null-agent", action="store_true", help="skip the null-agent run")
    verify.add_argument("--timeout", type=float, help="override both phase timeouts (seconds)")
    verify.add_argument(
        "--mutations",
        action="store_true",
        default=None,
        help="also break the oracle's outputs and commands and check the tests notice "
        "(ATL605, ATL606)",
    )
    verify.add_argument(
        "--mutation-limit",
        type=int,
        metavar="N",
        help="run at most N mutations per task (default 12, or mutation-limit in config)",
    )
    verify.add_argument(
        "--with-lint", action="store_true", help="also run the static rules on each task"
    )
    verify.add_argument("-v", "--verbose", action="store_true", help="show output of every run")
    _add_output_options(verify)
    _add_config_options(verify)

    rules = sub.add_parser("rules", help="list the rule catalog")
    rules.add_argument("--format", choices=("text", "json", "markdown"), default="text")

    new = sub.add_parser("new", help="scaffold a new task package that passes all checks")
    new.add_argument("name", help="task id, e.g. log-level-counts")
    new.add_argument("--dir", type=Path, default=Path(), help="parent directory")
    new.add_argument("--force", action="store_true", help="write into a non-empty directory")
    return parser


def _settings(args: argparse.Namespace) -> Settings:
    settings = resolve_settings(args.paths, args.config, args.isolated)
    changes: dict[str, object] = {}
    if args.select:
        changes["select"] = parse_rule_codes(args.select)
    if args.ignore:
        changes["ignore"] = tuple(settings.ignore) + parse_rule_codes(args.ignore)
    if args.fail_on:
        changes["fail_on"] = parse_fail_on(args.fail_on)
    return settings.replace(**changes) if changes else settings


def _use_color(choice: str, stream: TextIO) -> bool:
    if choice == "always":
        return True
    if choice == "never" or os.environ.get("NO_COLOR"):
        return False
    return hasattr(stream, "isatty") and stream.isatty()


def _emit(args: argparse.Namespace, results: list[TaskResult], verbose: bool = False) -> None:
    if args.format == "json":
        text = render_json(results)
    elif args.format == "sarif":
        text = render_sarif(results)
    else:
        stream = sys.stdout if args.output is None else None
        color = stream is not None and _use_color(args.color, stream)
        text = render_text(results, color=color, show_hints=not args.no_hints, verbose=verbose)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(text, encoding="utf-8")
    else:
        sys.stdout.write(text)


def cmd_check(args: argparse.Namespace) -> int:
    settings = _settings(args)
    results = lint_paths(args.paths, settings)
    _emit(args, results)
    return EXIT_FINDINGS if should_fail(results, settings.fail_on) else EXIT_OK


def cmd_verify(args: argparse.Namespace) -> int:
    from agent_task_lint.engine import lint_task
    from agent_task_lint.verify import make_backend, verify_task

    settings = _settings(args)
    if args.repeat < 1:
        raise ConfigError("--repeat must be at least 1")
    if args.mutation_limit is not None and args.mutation_limit < 1:
        raise ConfigError("--mutation-limit must be at least 1")
    backend = make_backend(args.backend)
    results: list[TaskResult] = []
    for task in discover_tasks(args.paths, settings.layout):
        result = verify_task(
            task,
            settings,
            backend,
            repeat=args.repeat,
            null_agent=not args.no_null_agent,
            timeout=args.timeout,
            mutations=args.mutations,
            mutation_limit=args.mutation_limit,
        )
        if args.with_lint:
            result.findings = sorted(
                lint_task(task, settings).findings + result.findings, key=lambda f: f.sort_key()
            )
        results.append(result)
    _emit(args, results, verbose=args.verbose)
    return EXIT_FINDINGS if should_fail(results, settings.fail_on) else EXIT_OK


def _rules_markdown(rules: list[Rule]) -> str:
    lines: list[str] = []
    for family in Family:
        members = [r for r in rules if r.info.family is family]
        if not members:
            continue
        lines += [f"**{family.label}**", "", "| ID | Severity | What it catches | Why it matters |"]
        lines.append("| --- | --- | --- | --- |")
        for registered in members:
            info = registered.info
            summary, rationale = (
                text.replace("|", "\\|") for text in (info.summary, info.rationale)
            )
            lines.append(
                f"| `{info.id}` | {info.severity.value} | **{info.name}**: {summary} | "
                f"{rationale} |"
            )
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def cmd_rules(args: argparse.Namespace) -> int:
    rules = all_rules()
    if args.format == "json":
        payload = [
            {
                "id": r.info.id,
                "name": r.info.name,
                "severity": r.info.severity.value,
                "family": r.info.family.value,
                "runtime": r.info.runtime,
                "summary": r.info.summary,
                "rationale": r.info.rationale,
                "hint": r.info.hint,
            }
            for r in rules
        ]
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
    elif args.format == "markdown":
        sys.stdout.write(_rules_markdown(rules))
    else:
        for registered in rules:
            info = registered.info
            kind = " (verify)" if info.runtime else ""
            sys.stdout.write(f"{info.id}  {info.severity.value:<7}  {info.name}{kind}\n")
            sys.stdout.write(f"        {info.summary}\n")
    return EXIT_OK


def cmd_new(args: argparse.Namespace) -> int:
    root = create_task(args.name, args.dir, force=args.force)
    sys.stdout.write(f"Created {root}\n")
    sys.stdout.write(f"Next: atl check {root} && atl verify --backend docker {root}\n")
    return EXIT_OK


COMMANDS = {"check": cmd_check, "verify": cmd_verify, "rules": cmd_rules, "new": cmd_new}


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return COMMANDS[args.command](args)
    except (ConfigError, DiscoveryError, RuleCrash, ScaffoldError, ValueError) as exc:
        sys.stderr.write(f"atl: error: {exc}\n")
        return EXIT_USAGE


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
