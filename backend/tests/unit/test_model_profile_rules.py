from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest


def _profile(**overrides):
    from app.domain.models import ModelProfile

    now = datetime(2026, 12, 25, tzinfo=UTC)
    values = dict(
        id=uuid4(),
        owner_id=uuid4(),
        purpose="chat",
        display_name="My model",
        protocol="openai_chat_completions",
        base_url="https://models.example/v1",
        model_name="model-a",
        parameters={"temperature": 0.2, "max_tokens": 2048},
        status="UNVERIFIED",
        is_default=False,
        capabilities={},
        last_verified_at=None,
        last_error_code=None,
        version=1,
        deleted_at=None,
        created_at=now,
        updated_at=now,
    )
    values.update(overrides)
    return ModelProfile(**values)


def test_normalize_parameters_accepts_only_bounded_whitelist() -> None:
    from app.domain.models import normalize_parameters

    assert normalize_parameters({}) == {}
    assert normalize_parameters({"temperature": 0.2, "max_tokens": 2048, "top_p": 0.9}) == {
        "temperature": 0.2,
        "max_tokens": 2048,
        "top_p": 0.9,
    }
    assert normalize_parameters({"temperature": 0, "max_tokens": 1, "top_p": 0.0}) == {
        "temperature": 0.0,
        "max_tokens": 1,
        "top_p": 0.0,
    }


@pytest.mark.parametrize(
    "raw",
    [
        {"model": "override"},
        {"messages": []},
        {"stop": ["x"]},
        {"temperature": 2.1},
        {"temperature": -0.1},
        {"temperature": True},
        {"temperature": float("nan")},
        {"top_p": 1.1},
        {"top_p": float("inf")},
        {"max_tokens": 0},
        {"max_tokens": 8193},
        {"max_tokens": 12.5},
        {"max_tokens": True},
        {"max_tokens": "100"},
        {"unknown": 1},
    ],
)
def test_normalize_parameters_rejects_invalid_or_unknown_values(raw) -> None:
    from app.domain.models import ParameterValidationError, normalize_parameters

    with pytest.raises(ParameterValidationError):
        normalize_parameters(raw)


def test_fingerprint_is_stable_with_canonical_parameters_and_changes_with_identity() -> None:
    from app.domain.models import model_profile_fingerprint

    base = _profile()
    reordered = _profile(
        id=base.id,
        owner_id=base.owner_id,
        parameters={"max_tokens": 2048, "temperature": 0.2},
    )
    first = model_profile_fingerprint(base)
    assert len(first) == 64
    assert first == model_profile_fingerprint(reordered)
    assert model_profile_fingerprint(base) == model_profile_fingerprint(
        _profile(id=base.id, owner_id=base.owner_id, status="AVAILABLE", version=7)
    )
    for changed in (
        _profile(id=base.id, owner_id=base.owner_id, model_name="model-b"),
        _profile(id=base.id, owner_id=base.owner_id, base_url="https://other.example/v1"),
        _profile(id=base.id, owner_id=base.owner_id, purpose="learning"),
        _profile(id=base.id, owner_id=uuid4()),
        _profile(id=base.id, owner_id=base.owner_id, parameters={"temperature": 0.3}),
    ):
        assert model_profile_fingerprint(changed) != first
    assert "models.example" not in first


def test_learning_profile_overrides_default_chat_and_falls_back() -> None:
    from app.domain.models import select_learning_profile

    owner = uuid4()
    earlier = datetime(2026, 12, 25, 1, tzinfo=UTC)
    older_chat = _profile(owner_id=owner, is_default=True, updated_at=earlier)
    newer_chat = _profile(owner_id=owner, is_default=True, updated_at=earlier + timedelta(hours=1))
    learning = _profile(owner_id=owner, purpose="learning", updated_at=earlier)
    assert select_learning_profile([older_chat, newer_chat]) is newer_chat
    assert select_learning_profile([older_chat, learning]) is learning

    deleted_learning = _profile(
        owner_id=owner,
        purpose="learning",
        updated_at=earlier + timedelta(hours=2),
        deleted_at=earlier + timedelta(hours=3),
    )
    assert select_learning_profile([older_chat, deleted_learning]) is older_chat
    assert select_learning_profile([_profile(owner_id=owner, is_default=False)]) is None
    assert select_learning_profile(
        [_profile(owner_id=owner, purpose="embedding")]
    ) is None
