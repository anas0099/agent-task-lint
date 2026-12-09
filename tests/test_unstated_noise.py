"""ATL401/ATL405 noise: grader-internal values that are not requirements.

Each test pairs a pattern that used to be reported with the closest real
requirement, which must still be reported.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

from agent_task_lint.config import Settings

from helpers import lint, of_rule, read_fixture

INSTRUCTION = read_fixture("clean-task/instruction.md")
HEADER = """
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

WORKDIR = Path(os.environ.get("ATL_WORKDIR", "/app"))
OUTPUT = WORKDIR / "level_counts.json"


def load() -> dict:
    return json.loads(OUTPUT.read_text())
"""


def task(make_task, body: str, instruction_extra: str = "") -> Path:
    files = {"tests/test_outputs.py": HEADER + body}
    if instruction_extra:
        files["instruction.md"] = INSTRUCTION + "\n" + instruction_extra + "\n"
    return make_task(files)


def messages(root: Path, rule_id: str = "ATL401", settings: Settings | None = None) -> list[str]:
    return [f.message for f in of_rule(lint(root, settings), rule_id)]


def reported(msgs: list[str], value: str) -> bool:
    return any(repr(value) in m for m in msgs)


# Prohibitions ----------------------------------------------------------------


def test_forbidden_values_are_not_requirements(make_task) -> None:
    body = """

def test_clean() -> None:
    data = load()
    assert "Traceback" not in json.dumps(data)
    assert not data["banner"].startswith("FATAL")
    assert data["status"] != "crashed"
    assert all(word not in data["banner"] for word in ("panic", "abort"))
    assert data["banner"].startswith("Summary OK")
"""
    msgs = messages(task(make_task, body))
    for value in ("Traceback", "FATAL", "crashed", "panic", "abort"):
        assert not reported(msgs, value), value
    assert reported(msgs, "Summary OK")
    assert reported(msgs, "banner")  # reading the key is still a requirement


def test_unittest_negative_assertions_are_skipped(make_task) -> None:
    body = """

import unittest


class TestLog(unittest.TestCase):
    def test_log(self) -> None:
        self.assertNotIn("Segmentation fault", load()["log"])
        self.assertIn("Summary OK", load()["log"])
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "Segmentation fault")
    assert reported(msgs, "Summary OK")


# Accepted alternatives -------------------------------------------------------

ALTERNATIVES = """

STOPS = ("TAA", "TAG", "TGA")


def test_stop_codon() -> None:
    assert load()["stop"] in {"TAA", "TAG", "TGA"}


def test_named_set() -> None:
    assert load()["last"] in STOPS


def test_any_option() -> None:
    assert any(code in load()["note"] for code in ("E100", "E200"))
"""


def test_alternatives_are_reported_once_per_set(make_task) -> None:
    msgs = messages(task(make_task, ALTERNATIVES))
    stop_sets = [m for m in msgs if "'TAA'" in m]
    assert len(stop_sets) == 2  # the inline set and STOPS, one finding each
    assert all("one of 'TAA', 'TAG', 'TGA'" in m for m in stop_sets)
    assert len([m for m in msgs if "'E100'" in m]) == 1
    assert not any("'TAG'" in m and "'TAA'" not in m for m in msgs)


def test_alternatives_are_stated_by_any_member(make_task) -> None:
    root = task(
        make_task, ALTERNATIVES, "Stop codons are `TAA` and friends; errors look like E100."
    )
    msgs = messages(root)
    assert not any(code in m for m in msgs for code in ("'TAA'", "'TAG'", "'TGA'", "'E200'"))


# f-strings -------------------------------------------------------------------


def test_format_specs_are_not_strings(make_task) -> None:
    body = """

def test_ids() -> None:
    data = load()
    for i in range(3):
        assert f"var_{i:02d}" in data["ids"]
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "02d")
    assert reported(msgs, "var_")  # the literal part of the id is still required


def test_path_segments_are_not_strings(make_task) -> None:
    body = """

DATA = Path("/tests/data")


def test_decrypt() -> None:
    n = 3
    expected = (DATA / f"large_n{n}.bin").read_bytes()
    assert (WORKDIR / "out.bin").read_bytes() == expected
"""
    assert not reported(messages(task(make_task, body)), "large_n")


# Grader-owned data -----------------------------------------------------------


def test_keys_of_expectations_built_by_a_helper(make_task) -> None:
    body = """

def _expected() -> dict:
    return {"wt": 1, "n_mutants": 2}


def test_counts() -> None:
    expected = _expected()
    assert load()["mutant_count"] == expected["n_mutants"]
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "n_mutants")
    assert reported(msgs, "mutant_count")


def test_lookup_table_keys_are_not_requirements(make_task) -> None:
    body = """

MASSES = {"Na": 22.98977, "K": 39.0983}


def test_mass() -> None:
    assert abs(load()["adduct_mass"] - MASSES["Na"]) < 1e-3
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "Na")
    assert reported(msgs, "adduct_mass")


GRADER_PROTOCOL = """

def _op_recover(req: dict) -> dict:
    return {"replayed": req["snapshot"], "ok": True}


HANDLERS = {"recover": _op_recover}


def handle(req: dict) -> dict:
    return HANDLERS[req["op"]](req)


def test_recover() -> None:
    result = handle({"op": "recover", "snapshot": [1, 2]})
    assert result["ok"]
    assert load()["recovered"] == result["replayed"]
"""


def test_keys_of_the_graders_own_protocol(make_task) -> None:
    msgs = messages(task(make_task, GRADER_PROTOCOL))
    for key in ("snapshot", "op", "ok", "replayed"):
        assert not reported(msgs, key), key
    assert reported(msgs, "recovered")


def test_grader_written_keys_on_agent_data_are_still_reported(make_task) -> None:
    body = (
        GRADER_PROTOCOL
        + """

@pytest.fixture
def report() -> dict:
    return load()


def test_fixture(report) -> None:
    assert report["ok"]


def _check(data: dict) -> None:
    assert data["replayed"] == [1, 2]


def test_helper() -> None:
    _check(load())
"""
    )
    msgs = messages(task(make_task, body))
    assert reported(msgs, "ok")  # read on a pytest fixture
    assert reported(msgs, "replayed")  # read on agent output passed to a helper


# Values the test feeds in ----------------------------------------------------


def test_values_the_test_supplies_are_not_requirements(make_task) -> None:
    body = """

def run_engine(snapshot: dict) -> dict:
    proc = subprocess.run(
        [sys.executable, "/app/engine.py"],
        input=json.dumps(snapshot), capture_output=True, text=True, check=True,
    )
    return json.loads(proc.stdout)


def test_echo() -> None:
    snapshot = {"entries": [{"key": "acct-7", "value": 10}]}
    state = run_engine(snapshot)
    assert state["balances"] == {"acct-7": 10}
    assert state["summary"] == "replayed 1 entry"
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "acct-7")
    assert reported(msgs, "replayed 1 entry")
    assert reported(msgs, "balances")


def test_http_request_bodies_are_supplied(make_task) -> None:
    body = """

import httpx


def test_probe() -> None:
    email = f"probe-{os.getpid()}@invalid.test"
    httpx.post("http://localhost:8000/users", json={"email": email})
    rows = httpx.get("http://localhost:8000/users").json()
    assert any(r["email"] == email for r in rows)
    assert rows[0]["created_by"] == "signup-form"
"""
    msgs = messages(task(make_task, body))
    assert not reported(msgs, "probe-")
    assert not reported(msgs, "@invalid.test")
    assert reported(msgs, "signup-form")
    assert reported(msgs, "created_by")


def test_a_helper_that_reads_by_parameter_is_not_an_input(make_task) -> None:
    body = """

def field(data: dict, name: str):
    return data[name]


def test_field() -> None:
    assert field(load(), "total_lines") == 11
    assert load()["total_lines"] > 0
"""
    assert reported(messages(task(make_task, body)), "total_lines")


# Environment databases -------------------------------------------------------


def test_sqlite_schema_in_the_environment_counts_as_stated(make_task) -> None:
    body = """

import sqlite3


def test_rows() -> None:
    conn = sqlite3.connect("/app/data/erp.db")
    conn.row_factory = sqlite3.Row
    for row in conn.execute("SELECT * FROM bom"):
        assert row["qty_per"] >= 0
"""
    root = task(make_task, body)
    assert reported(messages(root), "qty_per")
    db = root / "environment" / "data" / "erp.db"
    db.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE bom (parent_sku TEXT, qty_per REAL)")
        conn.execute("INSERT INTO bom VALUES ('secret-row-value', 1.5)")
    conn.close()
    assert not reported(messages(root), "qty_per")
    assert reported(messages(root, settings=Settings(search_environment=False)), "qty_per")


# ATL405: format specs ---------------------------------------------------------


def test_format_specs_in_messages_are_not_rounding_rules(make_task) -> None:
    body = """

def test_ratio() -> None:
    ratio = load()["error_ratio"]
    failures = []
    if ratio > 0.4:
        failures.append(f"ratio {ratio:.3f} is high")
    print(f"ratio={ratio:.4f}")
    assert ratio < 0.5, f"error ratio {ratio:.2f} is too high"
    assert not failures, "; ".join(failures)
"""
    msgs = messages(task(make_task, body), "ATL405")
    assert not [m for m in msgs if "rounding" in m]


def test_compared_format_specs_are_rounding_rules(make_task) -> None:
    body = """

def fmt(x: float) -> str:
    return f"{x:.2f}"


def test_ratio_text() -> None:
    assert load()["ratio_text"] == fmt(3 / 11)


def test_mean_text() -> None:
    mean = 1.25
    assert load()["mean_text"] == f"{mean:.1f}"
"""
    msgs = [m for m in messages(task(make_task, body), "ATL405") if "rounding" in m]
    assert any("2 decimal places" in m for m in msgs)
    assert any("1 decimal place" in m for m in msgs)
