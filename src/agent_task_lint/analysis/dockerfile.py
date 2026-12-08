"""A small, dependency-free Dockerfile parser.

It understands line continuations, comments, the ``escape`` parser directive,
heredocs (``RUN <<EOF``), instruction flags (``--from=builder``) and the JSON
array form of ``COPY``/``ADD``/``RUN``. That covers what the hygiene and leakage
rules need without pulling in a full BuildKit frontend.
"""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import dataclass, field

_HEREDOC = re.compile(r"<<(-?)\s*([\"']?)([A-Za-z_][A-Za-z0-9_]*)\2")
_DIRECTIVE = re.compile(r"^#\s*([a-zA-Z]+)\s*=\s*(.+?)\s*$")


@dataclass(frozen=True)
class Instruction:
    """One Dockerfile instruction with continuations folded into ``value``."""

    keyword: str
    value: str
    line: int
    end_line: int
    flags: dict[str, str] = field(default_factory=dict)
    args: tuple[str, ...] = ()
    heredoc: str = ""


@dataclass(frozen=True)
class FromImage:
    image: str
    tag: str | None
    digest: str | None
    alias: str | None


def _split_flags(value: str) -> tuple[dict[str, str], str]:
    flags: dict[str, str] = {}
    rest = value.lstrip()
    while rest.startswith("--"):
        token, _, remainder = rest.partition(" ")
        name, _, flag_value = token[2:].partition("=")
        flags[name.lower()] = flag_value
        rest = remainder.lstrip()
    return flags, rest


def _split_args(rest: str) -> tuple[str, ...]:
    stripped = rest.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list) and all(isinstance(item, str) for item in parsed):
            return tuple(parsed)
    try:
        return tuple(shlex.split(stripped, comments=False))
    except ValueError:
        return tuple(stripped.split())


def parse_dockerfile(text: str) -> list[Instruction]:
    """Parse Dockerfile text into instructions with 1-based line numbers."""
    lines = text.splitlines()
    escape = "\\"
    # Parser directives must appear before any instruction or comment.
    for raw in lines:
        match = _DIRECTIVE.match(raw.strip())
        if not match:
            break
        if match.group(1).lower() == "escape" and match.group(2) in ("`", "\\"):
            escape = match.group(2)

    instructions: list[Instruction] = []
    index = 0
    while index < len(lines):
        raw = lines[index]
        stripped = raw.strip()
        if not stripped or stripped.startswith("#"):
            index += 1
            continue
        start = index
        parts: list[str] = []
        current = raw.rstrip()
        while True:
            if current.endswith(escape):
                parts.append(current[: -len(escape)])
                index += 1
                # Skip comment and blank lines inside a continuation, as Docker does.
                while index < len(lines) and (
                    not lines[index].strip() or lines[index].strip().startswith("#")
                ):
                    index += 1
                if index >= len(lines):
                    break
                current = lines[index].rstrip()
                continue
            parts.append(current)
            break
        logical = " ".join(part.strip() for part in parts).strip()
        end = index
        index += 1

        keyword, _, value = logical.partition(" ")
        keyword = keyword.upper()
        heredoc_body = ""
        if keyword in ("RUN", "COPY", "ADD"):
            for match in _HEREDOC.finditer(value):
                strip_tabs, delimiter = match.group(1) == "-", match.group(3)
                body: list[str] = []
                while index < len(lines):
                    candidate = lines[index]
                    index += 1
                    check = candidate.lstrip("\t") if strip_tabs else candidate
                    if check.strip() == delimiter:
                        break
                    body.append(candidate)
                end = index - 1
                heredoc_body += "\n".join(body) + "\n"

        flags: dict[str, str] = {}
        args: tuple[str, ...] = ()
        if keyword in ("COPY", "ADD", "FROM", "RUN"):
            flags, rest = _split_flags(value)
            if keyword in ("COPY", "ADD"):
                args = _split_args(rest)
            elif keyword == "FROM":
                args = tuple(rest.split())
        instructions.append(
            Instruction(
                keyword=keyword,
                value=value.strip(),
                line=start + 1,
                end_line=end + 1,
                flags=flags,
                args=args,
                heredoc=heredoc_body,
            )
        )
    return instructions


def run_command(instruction: Instruction) -> str:
    """The shell command of a RUN instruction (JSON form joined, flags removed)."""
    _, rest = _split_flags(instruction.value)
    stripped = rest.strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return " ".join(str(item) for item in parsed)
    command = _HEREDOC.sub("", stripped)
    if instruction.heredoc:
        command = f"{command}\n{instruction.heredoc}"
    return command


def parse_from(instruction: Instruction) -> FromImage | None:
    """Split a FROM instruction into image, tag, digest and stage alias."""
    if not instruction.args:
        return None
    reference = instruction.args[0]
    alias = None
    if len(instruction.args) >= 3 and instruction.args[1].lower() == "as":
        alias = instruction.args[2]
    digest = None
    if "@" in reference:
        reference, digest = reference.split("@", 1)
    tag = None
    last_segment = reference.rsplit("/", 1)[-1]
    if ":" in last_segment:
        reference, tag = reference.rsplit(":", 1)
    return FromImage(image=reference, tag=tag, digest=digest, alias=alias)
