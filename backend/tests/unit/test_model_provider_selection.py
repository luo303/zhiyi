from datetime import UTC, datetime
from uuid import UUID, uuid4

from app.domain.models import ModelProfile, select_learning_profile


def _profile(
    *,
    purpose="chat",
    is_default=False,
    deleted_at=None,
    owner_id=None,
    updated_at=None,
    profile_id=None,
):
    now = updated_at or datetime(2026, 1, 1, tzinfo=UTC)
    return ModelProfile(
        id=profile_id or uuid4(),
        owner_id=owner_id if owner_id is not None else uuid4(),
        purpose=purpose,
        display_name="profile",
        protocol="openai_chat_completions",
        base_url="https://models.example/v1",
        model_name="model-a",
        parameters={},
        status="AVAILABLE",
        is_default=is_default,
        capabilities={},
        last_verified_at=now,
        last_error_code=None,
        version=1,
        deleted_at=deleted_at,
        created_at=now,
        updated_at=now,
    )


def test_prefers_newest_active_learning_profile_over_default_chat():
    old_learning = _profile(
        purpose="learning", updated_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    new_learning = _profile(
        purpose="learning", updated_at=datetime(2026, 1, 3, tzinfo=UTC)
    )
    default_chat = _profile(
        purpose="chat",
        is_default=True,
        updated_at=datetime(2026, 1, 4, tzinfo=UTC),
    )
    assert select_learning_profile([old_learning, default_chat, new_learning]) == new_learning


def test_falls_back_to_default_chat_when_no_active_learning_profile_exists():
    plain_chat = _profile(purpose="chat", is_default=False)
    default_chat = _profile(purpose="chat", is_default=True)
    deleted_learning = _profile(
        purpose="learning", deleted_at=datetime(2026, 1, 1, tzinfo=UTC)
    )
    embedding = _profile(purpose="embedding", is_default=True, owner_id=None)
    profiles = [plain_chat, deleted_learning, embedding, default_chat]
    assert select_learning_profile(profiles) == default_chat


def test_returns_none_without_active_default_or_learning_profile():
    owner_id = uuid4()
    profiles = [
        _profile(owner_id=owner_id, purpose="chat", is_default=False),
        _profile(owner_id=owner_id, purpose="learning", deleted_at=datetime.now(UTC)),
        _profile(owner_id=None, purpose="embedding", is_default=True),
    ]
    assert select_learning_profile(profiles) is None
    assert select_learning_profile([], owner_id=owner_id) is None


def test_filters_owner_when_owner_is_supplied():
    owner_id = uuid4()
    other_learning = _profile(owner_id=uuid4(), purpose="learning")
    deleted_default = _profile(
        owner_id=owner_id,
        purpose="chat",
        is_default=True,
        deleted_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert (
        select_learning_profile([other_learning, deleted_default], owner_id=owner_id) is None
    )
    own_chat = _profile(owner_id=owner_id, purpose="chat", is_default=True)
    profiles = [other_learning, deleted_default, own_chat]
    assert select_learning_profile(profiles, owner_id=owner_id) == own_chat


def test_recency_tie_breaks_deterministically_by_profile_id():
    stamp = datetime(2026, 1, 1, tzinfo=UTC)
    low = _profile(
        purpose="learning",
        updated_at=stamp,
        profile_id=UUID("00000000-0000-0000-0000-000000000001"),
    )
    high = _profile(
        purpose="learning",
        updated_at=stamp,
        profile_id=UUID("00000000-0000-0000-0000-000000000002"),
    )
    assert select_learning_profile([low, high]) == high
    assert select_learning_profile([high, low]) == high
