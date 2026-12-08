"""ATL5xx Dockerfile hygiene rules."""

from __future__ import annotations

import pytest

from agent_task_lint.analysis.dockerfile import parse_dockerfile, parse_from

from helpers import RuleCase, assert_fires, assert_quiet, lint, of_rule, read_fixture

CLEAN_TEST_SH = read_fixture("clean-task/tests/test.sh")
# Built by concatenation so the repository never contains a token-shaped string.
FAKE_AWS_KEY = "AKIA" + "Q" * 16


def dockerfile(*lines: str) -> dict[str, str]:
    return {"environment/Dockerfile": "\n".join(lines) + "\n"}


CASES = [
    RuleCase(
        "ATL501",
        positive=dockerfile("FROM python", "WORKDIR /app"),
        negative=dockerfile(
            "FROM python:3.12-slim-bookworm AS build",
            "FROM build",
            "FROM debian@sha256:" + "0" * 64,
        ),
        note="no-tag",
    ),
    RuleCase(
        "ATL501",
        positive=dockerfile("FROM --platform=linux/amd64 python:latest"),
        negative=dockerfile("ARG BASE=python:3.12-slim", "FROM ${BASE}"),
        note="latest",
    ),
    RuleCase(
        "ATL502",
        positive=dockerfile("FROM debian:12-slim", "RUN apt-get update && apt-get install -y curl"),
        negative=dockerfile(
            "FROM debian:12-slim",
            "RUN apt-get update \\",
            "    && apt-get install -y --no-install-recommends curl=7.88.1-10+deb12u8",
        ),
    ),
    RuleCase(
        "ATL503",
        positive=dockerfile("FROM python:3.12-slim", "RUN pip install pytest 'numpy>=2'"),
        negative=dockerfile(
            "FROM python:3.12-slim",
            "RUN python -m pip install --upgrade pip && pip install pytest==8.3.4 ./vendor/tool",
        ),
        note="dockerfile",
    ),
    RuleCase(
        "ATL503",
        positive={
            **dockerfile("FROM python:3.12-slim", "RUN pip install -r requirements.txt"),
            "environment/requirements.txt": "pytest==8.3.4\nrequests\n",
        },
        negative={
            **dockerfile("FROM python:3.12-slim", "RUN pip install -r requirements.txt"),
            "environment/requirements.txt": "pytest==8.3.4\nrequests==2.32.3  # http\n",
        },
        note="requirements",
    ),
    RuleCase(
        "ATL503",
        positive={"tests/test.sh": CLEAN_TEST_SH.replace("cd ", "pip install pytest\ncd ")},
        negative={
            "tests/test.sh": CLEAN_TEST_SH.replace("cd ", "uv pip install pytest==8.3.4\ncd ")
        },
        note="test-script",
    ),
    RuleCase(
        "ATL504",
        positive=dockerfile("FROM python:3.12-slim", "ENV OPENWEATHER_API_KEY=abc123"),
        negative=dockerfile(
            "FROM python:3.12-slim", "ENV AUTHOR=jane PYTHONUNBUFFERED=1", "ARG VERSION=1.0"
        ),
        note="name",
    ),
    RuleCase(
        "ATL504",
        positive=dockerfile("FROM python:3.12-slim", "ARG GITHUB_TOKEN"),
        note="build-arg",
    ),
    RuleCase(
        "ATL504",
        positive=dockerfile("FROM python:3.12-slim", f"ENV CLOUD_ID={FAKE_AWS_KEY}"),
        note="value",
    ),
    RuleCase(
        "ATL505",
        positive=dockerfile("FROM python:3.12-slim", "COPY . /app", "RUN cd /app && pytest -q"),
        negative=dockerfile(
            "FROM python:3.12-slim", "RUN pip install --no-cache-dir pytest==8.3.4"
        ),
        note="pytest",
    ),
    RuleCase(
        "ATL505",
        positive=dockerfile("FROM python:3.12-slim", "RUN bash /opt/solve.sh"),
        note="oracle",
    ),
    RuleCase(
        "ATL506",
        positive=dockerfile("FROM python:3.12-slim", "ADD https://example.com/data.tgz /data/"),
        negative=dockerfile(
            "FROM python:3.12-slim",
            "ADD --checksum=sha256:" + "a" * 64 + " https://example.com/data.tgz /data/",
        ),
        note="add",
    ),
    RuleCase(
        "ATL506",
        positive=dockerfile("FROM python:3.12-slim", "RUN curl -fsSL https://get.example.com | sh"),
        note="pipe",
    ),
]


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_fires(case: RuleCase, make_task) -> None:
    assert_fires(case, make_task)


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.id)
def test_rule_stays_quiet(case: RuleCase, make_task) -> None:
    assert_quiet(case, make_task)


def test_parser_handles_continuations_comments_and_heredocs() -> None:
    text = (
        "# syntax=docker/dockerfile:1\n"
        "FROM python:3.12-slim AS base\n"
        "RUN apt-get update \\\n"
        "    # a comment inside a continuation\n"
        "    && apt-get install -y git\n"
        "RUN <<EOF\n"
        "pip install requests\n"
        "EOF\n"
        'COPY ["a b.txt", "/app/"]\n'
    )
    instructions = parse_dockerfile(text)
    assert [i.keyword for i in instructions] == ["FROM", "RUN", "RUN", "COPY"]
    assert instructions[1].line == 3 and instructions[1].end_line == 5
    assert "pip install requests" in instructions[2].heredoc
    assert instructions[3].args == ("a b.txt", "/app/")
    image = parse_from(instructions[0])
    assert image is not None and (image.image, image.tag, image.alias) == (
        "python",
        "3.12-slim",
        "base",
    )


def test_registry_port_is_not_a_tag(make_task) -> None:
    root = make_task(dockerfile("FROM registry.local:5000/team/python"))
    (finding,) = of_rule(lint(root), "ATL501")
    assert "no tag" in finding.message


def test_secret_value_is_not_echoed(make_task) -> None:
    root = make_task(dockerfile("FROM python:3.12-slim", f"ENV CLOUD_ID={FAKE_AWS_KEY}"))
    (finding,) = of_rule(lint(root), "ATL504")
    assert FAKE_AWS_KEY not in finding.message
