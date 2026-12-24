from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

from sqlalchemy import text


def test_concurrent_create_replay_conflict_and_isolation(api):
    owner = api("same@example.org")
    second = api()
    second.cookies.update(owner.cookies)
    second.headers["X-CSRF-Token"] = owner.headers["X-CSRF-Token"]
    other = api("other@example.org")
    url = "/api/v1/courses"
    headers = {"Idempotency-Key": str(uuid4())}
    body = {"title": "one", "description": "sample"}
    barrier = Barrier(2)

    def submit(client):
        barrier.wait(timeout=10)
        return client.post(url, json=body, headers=headers)

    with ThreadPoolExecutor(2) as pool:
        first, replay = pool.map(submit, [owner, second])
    assert first.status_code == replay.status_code == 201
    assert first.json() == replay.json()
    with owner.app.state.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM courses")) == 1
        assert db.scalar(text("SELECT count(*) FROM idempotency_records")) == 1
    course = first.json()
    assert (
        owner.patch(url + "/" + course["id"], json={"version": 1, "title": "two"}).status_code
        == 200
    )
    assert owner.post(url, headers=headers, json=dict(reversed(body.items()))).json() == course
    conflict = owner.post(url, headers=headers, json={"title": "different"})
    assert conflict.status_code == 409 and conflict.json()["code"] == "IDEMPOTENCY_CONFLICT"
    assert other.post(url, headers=headers, json=body).json()["id"] != course["id"]


def test_failure_rolls_back_reservation_and_course(api, monkeypatch):
    from app.core.errors import ApiError
    from app.services.idempotency import IdempotencyService

    client = api("rollback@example.org")
    headers = {"Idempotency-Key": str(uuid4())}
    url = "/api/v1/courses"

    def fail(*args):
        raise ApiError("DEPENDENCY_UNAVAILABLE", "test", 503)

    with monkeypatch.context() as patch:
        patch.setattr(IdempotencyService, "complete", fail)
        assert client.post(url, json={"title": "demo"}, headers=headers).status_code == 503
    with client.app.state.sessions() as db:
        assert db.scalar(text("SELECT count(*) FROM courses")) == 0
        assert db.scalar(text("SELECT count(*) FROM idempotency_records")) == 0
    assert client.post(url, json={"title": "demo"}, headers=headers).status_code == 201
