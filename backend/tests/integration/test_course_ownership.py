from uuid import UUID, uuid4

import pytest
from app.core.errors import ApiError
from sqlalchemy import text

URL = "/api/v1/courses"


def create(client, title="A", **extra):
    return client.post(
        URL, headers={"Idempotency-Key": str(uuid4())}, json={"title": title, **extra}
    )


def test_ownership_and_pagination(api):
    owner, other = api("first@example.org"), api("other@example.org")
    course = create(owner).json()
    assert course["answer_mode"] == "COURSE_ONLY"
    assert "active_index_alias" not in course
    url = URL + "/" + course["id"]
    assert owner.get(url).json() == course
    assert create(other, owner_id=course["id"]).status_code == 422
    assert create(owner, generation_profile_id=str(uuid4())).status_code == 404
    assert (
        owner.patch(url, json={"version": 1, "generation_profile_id": str(uuid4())}).status_code
        == 404
    )
    assert other.get(URL).json()["items"] == []
    assert other.get(url).status_code == 404
    assert other.patch(url, json={"version": 1, "title": "B"}).status_code == 404
    assert other.delete(url + "?confirm=true", headers={"If-Match": '"1"'}).status_code == 404
    assert other.get(url + "/memory-settings").status_code == 404
    assert (
        other.patch(
            url + "/memory-settings", json={"version": 1, "personalization_enabled": False}
        ).status_code
        == 404
    )
    assert create(owner, "B").status_code == 201
    page = owner.get(URL, params={"limit": 1}).json()
    assert page["has_more"] and page["items"][0]["title"] == "B"
    params = {"cursor": page["next_cursor"]}
    assert owner.get(URL, params=params).json()["items"] == [course]
    for client, query in [(other, params), (owner, params | {"include_archived": True})]:
        assert client.get(URL, params=query).json()["code"] == "CURSOR_INVALID"
    with owner.app.state.sessions() as db:
        assert db.scalar(text("SELECT count(DISTINCT active_index_alias) FROM courses")) == 2


def test_update_settings_and_archive(api):
    client = api("first@example.org")
    url = URL + "/" + create(client).json()["id"]
    mode = "COURSE_WITH_GENERAL_KNOWLEDGE"
    update = client.patch(url, json={"version": 1, "title": "new", "answer_mode": mode})
    assert update.json()["version"] == 2
    assert client.get(url).json()["answer_mode"] == mode
    assert client.patch(url, json={"version": 1, "title": "bad"}).status_code == 409
    settings = url + "/memory-settings"
    change = client.patch(
        settings, headers={"If-Match": '"2"'}, json={"memory_capture_enabled": False}
    )
    assert change.json()["memory_settings_version"] == 2
    assert client.get(settings).json()["personalization_enabled"] is True
    assert client.get(url).json()["memory_capture_enabled"] is False
    assert (
        client.patch(settings, json={"version": 3, "personalization_enabled": False}).status_code
        == 200
    )
    assert client.delete(url + "?confirm=true", headers={"If-Match": '"3"'}).status_code == 409
    assert client.delete(url + "?confirm=true", headers={"If-Match": '"4"'}).status_code == 204
    assert client.get(url).status_code == 404
    service = client.app.state.courses
    user = UUID(client.get("/api/v1/auth/session").json()["user_id"])
    course = UUID(url.rsplit("/", 1)[1])
    with pytest.raises(ApiError) as error:
        service.get_owned_course(user, course)
    assert error.value.status == 404
    assert service.get_owned_course(user, course, include_archived=True).course_id == course
    assert client.get(settings).status_code == 404
    assert client.get(URL).json()["items"] == []
    archived = client.get(URL + "?include_archived=true").json()["items"][0]
    assert archived["archived_at"]
    assert (
        client.patch(url, json={"version": archived["version"], "restore": True}).status_code == 200
    )
    assert client.get(url).json()["archived_at"] is None


def test_write_needs_origin_and_session_csrf(api):
    client = api("user@example.org")
    foreign = api("foreign@example.org")
    client.headers["Origin"] = "https://invalid.example"
    assert create(client).status_code == 403
    client.headers["Origin"] = "https://testserver"
    client.headers["X-CSRF-Token"] = foreign.headers["X-CSRF-Token"]
    assert create(client).json()["code"] == "CSRF_INVALID"
    assert client.get(URL).json()["items"] == []
