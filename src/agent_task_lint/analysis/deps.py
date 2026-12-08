"""Packages the grader installs for itself, read from the verifier side of a task.

Harbor-style tasks build a separate verifier image from tests/ (a Dockerfile plus
a pyproject.toml or requirements file) or install grader libraries in test.sh.
Modules from those packages are grader dependencies, not the agent's code, so
the interface and import rules should not ask the instruction to name them.
"""

from __future__ import annotations

import re
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from agent_task_lint.analysis.files import read_text
from agent_task_lint.analysis.shell import join_continuations

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

# Distributions whose import name is not derivable from the distribution name.
DIST_TO_IMPORT = {
    "pillow": "pil",
    "beautifulsoup4": "bs4",
    "scikit_learn": "sklearn",
    "scikit_image": "skimage",
    "pyyaml": "yaml",
    "opencv_python": "cv2",
    "opencv_python_headless": "cv2",
    "attrs": "attr",
    "pyzmq": "zmq",
    "protobuf": "google",
    "drake": "pydrake",
}

_INSTALL = re.compile(
    r"\b(?:pip3?\s+install|uv\s+pip\s+install|uv\s+add|uv\s+tool\s+install|pipx\s+install|"
    r"(?:conda|mamba|micromamba)\s+install|apt-get\s+install|apt\s+install)\b(.*)"
)
_WITH = re.compile(r"--with[= ]\s*([^\s]+)")
_RUN_TOOL = re.compile(r"\b(?:uvx|uv\s+tool\s+run|pipx\s+run)\b(.*)")
_RUN_OPTIONS_WITH_VALUE = frozenset({"--with", "--from", "-p", "--python", "--spec"})
_SEPARATORS = re.compile(r"&&|\|\||[;|]")
_OPTIONS_WITH_VALUE = frozenset(
    {
        "-r",
        "--requirement",
        "-c",
        "--constraint",
        "-i",
        "--index-url",
        "--extra-index-url",
        "-f",
        "--find-links",
        "-t",
        "--target",
        "--prefix",
        "-p",
        "--python",
        "-n",
        "--name",
        "--channel",
    }
)
_LOCK_NAME = re.compile(r'^name\s*=\s*"([^"]+)"', re.M)
_CONDA_URL = re.compile(r"/([A-Za-z0-9_.+-]+?)-\d[^/\s]*\.(?:conda|tar\.bz2)\b")
_YAML_DEP = re.compile(r"^\s*-\s+([A-Za-z0-9][A-Za-z0-9_.-]*)", re.M)
_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9_.-]*)")


def normalize(name: str) -> str:
    return re.sub(r"[-.]+", "_", name.strip().lower())


def _names_for(dist: str) -> Iterator[str]:
    """Import names a distribution may provide: its normalized name, its last
    dash-separated part (``harbor-rewardkit`` -> ``rewardkit``, ``python3-numpy``
    -> ``numpy``) and a few well-known renames."""
    match = _REQ_NAME.match(dist)
    if not match:
        return
    full = normalize(match.group(1))
    yield full
    if "_" in full:
        yield full.rsplit("_", 1)[-1]
    if full in DIST_TO_IMPORT:
        yield DIST_TO_IMPORT[full]


def _strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)


def _pyproject(text: str) -> Iterator[str]:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError:
        return
    project = data.get("project", {})
    yield from _strings(project.get("dependencies", []))
    yield from _strings(project.get("optional-dependencies", {}))
    for group in data.get("dependency-groups", {}).values():
        yield from (item for item in group if isinstance(item, str))
    tool = data.get("tool", {})
    yield from _strings(tool.get("uv", {}).get("dev-dependencies", []))
    poetry = tool.get("poetry", {})
    yield from poetry.get("dependencies", {}).keys()
    yield from poetry.get("dev-dependencies", {}).keys()


def _requirements(text: str) -> Iterator[str]:
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if line and not line.startswith("-"):
            yield line


def _first_plain_token(tokens: list[str], with_value: frozenset[str]) -> str | None:
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
        elif token.startswith("-"):
            skip_next = token in with_value
        else:
            return token.strip("'\"")
    return None


def _install_commands(text: str) -> Iterator[str]:
    """Package names in ``pip install``-style commands and ``--with`` options."""
    for _, line in join_continuations(text):
        for segment in _SEPARATORS.split(line):
            yield from (token.strip("'\"") for token in _WITH.findall(segment))
            run = _RUN_TOOL.search(segment)
            if run:
                tool = _first_plain_token(run.group(1).split(), _RUN_OPTIONS_WITH_VALUE)
                if tool:
                    yield tool
            match = _INSTALL.search(segment)
            if not match:
                continue
            skip_next = False
            for token in match.group(1).split():
                token = token.strip("'\"")
                if skip_next:
                    skip_next = False
                    continue
                if token.startswith("-"):
                    skip_next = token in _OPTIONS_WITH_VALUE
                    continue
                if any(mark in token for mark in ("/", "$", "://")) or token.startswith("."):
                    continue
                yield token


def _dists_in(path: Path, text: str) -> Iterable[str]:
    name = path.name.lower()
    if name == "pyproject.toml":
        return _pyproject(text)
    if name.startswith("requirements") and name.endswith((".txt", ".in")):
        return _requirements(text)
    if name.endswith(".lock") or name.startswith("pylock"):
        return [*_LOCK_NAME.findall(text), *_CONDA_URL.findall(text)]
    if name.startswith("environment") and name.endswith((".yml", ".yaml")):
        return _YAML_DEP.findall(text)
    if name == "dockerfile" or name.endswith((".dockerfile", ".sh")):
        return _install_commands(text)
    return []


def verifier_dependency_names(test_files: Iterable[Path]) -> frozenset[str]:
    names: set[str] = set()
    for path in test_files:
        text = read_text(path, limit=5_000_000)
        if not text:
            continue
        for dist in _dists_in(path, text):
            names.update(_names_for(dist))
    return frozenset(names)
