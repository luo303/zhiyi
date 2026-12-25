import json

import pytest

from app.memory.extraction import _validate_proposals
from app.memory.service import (
    MemoryInvalid,
    clean_value,
    safe_content,
    search_terms,
)


def test_search_terms_mixes_chinese_bigrams_and_words() -> None:
    terms = search_terms("我在学习 Python 时更喜欢先看结论")
    assert "结论" in terms
    assert "python" in terms


def test_safe_content_rejects_credentials_but_allows_risk_words() -> None:
    assert safe_content("回答时先给结论")
    assert safe_content("risk-management")
    assert not safe_content("我的密码是 123456")
    assert not safe_content("password: hunter2")
    assert not safe_content("Bearer abcdefghijklmnop")


def test_clean_value_limits_length_and_secrets() -> None:
    assert clean_value("  我在学习时\n更喜欢先看结论  ") == "我在学习时 更喜欢先看结论"
    with pytest.raises(MemoryInvalid):
        clean_value("x" * 151)
    with pytest.raises(MemoryInvalid):
        clean_value("我的密钥是 abc")


def _proposal(source_id: int, **overrides):
    memory = {
        "action": "create",
        "category": "preference",
        "value": "回答时先给结论",
        "scope": "",
        "certainty": "explicit",
        "evidence": "先给结论",
        "target_id": 0,
        "base_version": 0,
    }
    memory.update(overrides)
    return {"source_id": source_id, "memory": memory}


def test_validate_proposals_requires_real_evidence_and_targets() -> None:
    turns = [{"id": 10, "content": "请记住：我在回答时更喜欢先给结论。"}]
    valid = _validate_proposals(json.dumps([_proposal(10)]), turns, {})
    assert valid is not None and len(valid) == 1
    assert valid[0]["action"] == "create"

    bad_evidence = _validate_proposals(
        json.dumps([_proposal(10, evidence="发言中没有这句话")]), turns, {}
    )
    assert bad_evidence is None

    bad_target = _validate_proposals(
        json.dumps(
            [_proposal(10, action="update", target_id=7, base_version=1)]
        ),
        turns,
        {},
    )
    assert bad_target is None

    assert _validate_proposals("not json", turns, {}) is None
    assert _validate_proposals("[]", turns, {}) == []


def test_validate_proposals_allows_update_target_from_related() -> None:
    turns = [{"id": 10, "content": "请记住：我在回答时更喜欢先给结论。"}]
    raw = json.dumps(
        [_proposal(10, action="update", target_id=7, base_version=2, value="回答时先给结论，再解释")]
    )
    proposals = _validate_proposals(raw, turns, {7: 2})
    assert proposals is not None
    assert proposals[0]["target_id"] == 7
    assert proposals[0]["base_version"] == 2
