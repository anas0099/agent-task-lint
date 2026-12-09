"""The rule catalog: complete, consistently numbered, tested and documented."""

from __future__ import annotations

import re
from pathlib import Path

import test_rules_dockerfile
import test_rules_leakage
import test_rules_reward
import test_rules_structure
import test_rules_unstated
from agent_task_lint.cli import _rules_markdown
from agent_task_lint.model import Family
from agent_task_lint.registry import all_rules

README = Path(__file__).resolve().parent.parent / "README.md"
FAMILY_DIGIT = {
    Family.STRUCTURE: "1",
    Family.LEAKAGE: "2",
    Family.REWARD_HACKING: "3",
    Family.UNSTATED: "4",
    Family.DOCKERFILE: "5",
    Family.VERIFICATION: "6",
}
RUNTIME_TESTED = {"ATL601", "ATL602", "ATL603", "ATL604", "ATL605", "ATL606"}


def test_ids_names_and_families_are_consistent() -> None:
    rules = all_rules()
    names = [r.info.name for r in rules]
    assert len(names) == len(set(names))
    for registered in rules:
        info = registered.info
        assert re.fullmatch(r"ATL[1-6]\d\d", info.id)
        assert info.id[3] == FAMILY_DIGIT[info.family]
        assert re.fullmatch(r"[a-z]+(-[a-z]+)*", info.name)
        assert info.runtime == (registered.check is None)
        for text in (info.summary, info.rationale, info.hint):
            assert text.strip() and text == text.strip()


def test_every_static_rule_has_positive_and_negative_cases() -> None:
    cases = (
        test_rules_structure.CASES
        + test_rules_leakage.CASES
        + test_rules_reward.CASES
        + test_rules_unstated.CASES
        + test_rules_dockerfile.CASES
    )
    covered = {case.rule_id for case in cases}
    static = {r.id for r in all_rules() if not r.info.runtime}
    assert static == covered
    runtime = {r.id for r in all_rules() if r.info.runtime}
    assert runtime == RUNTIME_TESTED


def test_readme_rule_table_is_in_sync() -> None:
    text = README.read_text(encoding="utf-8")
    match = re.search(r"<!-- rules:start -->\n(.*?)<!-- rules:end -->", text, re.S)
    assert match, "README is missing the generated rule table markers"
    assert match.group(1).strip() == _rules_markdown(all_rules()).strip(), (
        "Regenerate the table with: atl rules --format markdown"
    )
