"""Content similarity used by the leakage rules (ATL202, ATL203)."""

from __future__ import annotations

import random
import time

from agent_task_lint.analysis.files import similarity


def _code(seed: int, lines: int) -> str:
    rng = random.Random(seed)
    names = ["total", "count", "value", "items", "result", "index", "row", "path"]
    out = []
    for i in range(lines):
        a, b = rng.choice(names), rng.choice(names)
        out.append(f"    {a}_{i} = compute({b}, {rng.randint(0, 9999)})  # step {i}")
    return "def run():\n" + "\n".join(out) + "\n"


def test_identical_and_whitespace_only_differences_are_full_matches() -> None:
    text = _code(1, 50)
    assert similarity(text, text) == 1.0
    reformatted = text.replace("    ", "\t").replace(" = ", "   =   ")
    assert similarity(text, reformatted) == 1.0


def test_small_edit_stays_above_default_threshold() -> None:
    text = _code(2, 200)
    lines = text.splitlines()
    lines[50] = "    patched = True"
    assert similarity(text, "\n".join(lines)) >= 0.9


def test_unrelated_files_score_low() -> None:
    assert similarity(_code(3, 200), _code(4, 200)) < 0.5


def test_tiny_texts_are_ignored() -> None:
    assert similarity("x = 1", "x = 1") == 0.0


def test_minified_long_lines_are_compared_in_pieces() -> None:
    items = ",".join(f'{{"id":{i},"name":"item{i}","tags":["a","b"]}}' for i in range(300))
    edited = items.replace('"name":"item7"', '"name":"changed"')
    assert similarity(f"[{items}]", f"[{edited}]") >= 0.9


def test_large_similar_alphabet_files_compare_quickly() -> None:
    # Two ~150 KB code files with the same character distribution. Comparing them
    # character by character took tens of seconds per pair.
    left, right = _code(5, 2500), _code(6, 2500)
    start = time.perf_counter()
    similarity(left, right)
    similarity(left, left.replace("compute", "calc", 10))
    assert time.perf_counter() - start < 2.0
