from uuid import uuid4

import pytest

COURSES = "/api/v1/courses"


def test_course_session_required(client):
    assert client.get(COURSES).status_code == 401
    assert client.post(COURSES, json={"title": "test"}).status_code == 401


@pytest.fixture
def writer(client):
    from app.api.v1.identity import verified
    from app.schemas.common import AuthenticatedUser

    user = AuthenticatedUser(user_id=uuid4(), session_id=uuid4(), csrf_verified=True)
    client.app.dependency_overrides[verified] = lambda: user
    return client


@pytest.mark.parametrize(
    "extra",
    [
        {"owner_id": str(uuid4())},
        {"active_index_alias": "test"},
        {"title": "  "},
        {"title": "x" * 121},
        {"description": "x" * 2001},
        {"generation_profile_id": "bad"},
    ],
)
def test_creation_schema(writer, extra):
    response = writer.post(
        COURSES, headers={"Idempotency-Key": "test"}, json={"title": "x"} | extra
    )
    assert response.status_code == 422


def test_keys_and_versions(writer):
    for headers in [{}, {"Idempotency-Key": "k" * 129}]:
        assert writer.post(COURSES, headers=headers, json={"title": "x"}).status_code == 422
    url = f"{COURSES}/{uuid4()}"
    for body in [
        {"title": "x"},
        {"version": 1},
        {"version": 1, "title": None},
        {"version": 1, "answer_mode": "BAD"},
        {"version": 1, "owner_id": "bad"},
    ]:
        assert writer.patch(url, json=body).status_code == 422
    assert writer.delete(url, headers={"If-Match": '"1"'}).status_code == 422
