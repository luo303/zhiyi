import json
import uuid

MARKDOWN = (
    "# 等价类划分\n"
    "等价类划分是一种黑盒测试方法。它把输入域划分为若干等价类，并从每个等价类中选取代表性数据。\n"
)


def _register(client, prefix: str):
    email = f"{prefix}-{uuid.uuid4().hex[:8]}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "test-password-123"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _prepare_course(client, headers, course_title: str = "软件测试") -> dict:
    response = client.post(
        "/api/v1/courses",
        headers=headers,
        json={"title": course_title, "description": "memory test"},
    )
    assert response.status_code == 201, response.text
    course = response.json()
    upload = client.post(
        f"/api/v1/courses/{course['id']}/documents",
        headers=headers,
        files={"file": ("测试.md", MARKDOWN.encode("utf-8"), "text/markdown")},
    )
    assert upload.status_code == 202, upload.text
    documents = client.get(
        f"/api/v1/courses/{course['id']}/documents", headers=headers
    ).json()
    assert documents[0]["status"] == "ready", documents[0]
    return course


def _configure_model(client, headers) -> None:
    response = client.put(
        "/api/v1/model-settings",
        headers=headers,
        json={
            "base_url": "https://example.com/v1",
            "model": "fake-chat",
            "api_key": "sk-memory-test-secret",
        },
    )
    assert response.status_code == 200, response.text


def _create_conversation(client, headers, course_id: int) -> dict:
    response = client.post(
        f"/api/v1/courses/{course_id}/conversations",
        headers=headers,
        json={},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _send(client, headers, conversation_id: int, content: str):
    return client.post(
        f"/api/v1/conversations/{conversation_id}/messages",
        headers=headers,
        json={"content": content},
    )


def _memories(client, headers) -> list[dict]:
    response = client.get("/api/v1/memories", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _candidates(client, headers) -> list[dict]:
    response = client.get("/api/v1/memory-candidates", headers=headers)
    assert response.status_code == 200, response.text
    return response.json()["items"]


def _extraction_input(call: dict) -> dict:
    return json.loads(call["messages"][1]["content"])


def _proposal_response(
    turn: dict,
    *,
    value: str,
    evidence: str,
    action: str = "create",
    category: str = "preference",
    scope: str = "",
    certainty: str = "explicit",
    target_id: int = 0,
    base_version: int = 0,
) -> str:
    return json.dumps(
        [
            {
                "source_id": turn["source_id"],
                "memory": {
                    "action": action,
                    "category": category,
                    "value": value,
                    "scope": scope,
                    "certainty": certainty,
                    "evidence": evidence,
                    "target_id": target_id,
                    "base_version": base_version,
                },
            }
        ],
        ensure_ascii=False,
    )


def test_auto_mode_extracts_memory_and_injects_it_across_conversations(client, fake_models) -> None:
    headers = _register(client, "memory-auto")
    course = _prepare_course(client, headers)
    _configure_model(client, headers)
    calls = {"count": 0}

    def handler(call: dict) -> str:
        calls["count"] += 1
        if calls["count"] > 1:
            return "[]"
        data = _extraction_input(call)
        turn = data["turns"][0]
        return _proposal_response(
            turn,
            value="回答时喜欢先给结论，再解释原因",
            evidence="更喜欢先给结论",
        )

    fake_models.extraction_handler = handler
    conversation = _create_conversation(client, headers, course["id"])
    response = _send(client, headers, conversation["id"], "请记住：我在回答时更喜欢先给结论。")
    assert response.status_code == 200, response.text
    assert len(fake_models.extraction_calls) == 1
    assert calls["count"] == 1
    fake_models.extraction_calls.clear()

    items = _memories(client, headers)
    assert len(items) == 1
    assert items[0]["value"] == "回答时喜欢先给结论，再解释原因"
    assert items[0]["source"] == "chat"
    assert items[0]["automatic"] is True
    assert items[0]["evidence"] == "更喜欢先给结论"
    assert items[0]["version"] == 1
    profile = client.get("/api/v1/memories/profile", headers=headers).json()
    assert [item["text"] for item in profile["behavior"]] == ["回答时喜欢先给结论，再解释原因"]

    second = _create_conversation(client, headers, course["id"])
    response = _send(client, headers, second["id"], "等价类划分是什么？")
    assert response.status_code == 200, response.text
    system_prompt = fake_models.chat_calls[-1]["messages"][0]["content"]
    assert "用户的稳定画像" in system_prompt
    assert "回答时喜欢先给结论" in system_prompt

    fake_models.extraction_calls.clear()
    items = _memories(client, headers)
    assert len(items) == 1


def test_auto_mode_keeps_inferred_and_rule_proposals_pending(client, fake_models) -> None:
    headers = _register(client, "memory-guard")
    course = _prepare_course(client, headers)
    _configure_model(client, headers)

    def handler(call: dict) -> str:
        data = _extraction_input(call)
        turn = data["turns"][-1]
        return json.dumps(
            [
                {
                    "source_id": turn["source_id"],
                    "memory": {
                        "action": "create",
                        "category": "profile",
                        "value": "学习时容易分心",
                        "scope": "",
                        "certainty": "inferred",
                        "evidence": "我学习时容易分心",
                        "target_id": 0,
                        "base_version": 0,
                    },
                },
                {
                    "source_id": turn["source_id"],
                    "memory": {
                        "action": "create",
                        "category": "rule",
                        "value": "回答时提醒我保持专注",
                        "scope": "",
                        "certainty": "explicit",
                        "evidence": "回答时提醒我保持专注",
                        "target_id": 0,
                        "base_version": 0,
                    },
                },
            ],
            ensure_ascii=False,
        )

    fake_models.extraction_handler = handler
    conversation = _create_conversation(client, headers, course["id"])
    content = "我学习时容易分心，回答时提醒我保持专注。"
    assert _send(client, headers, conversation["id"], content).status_code == 200
    assert _memories(client, headers) == []
    candidates = _candidates(client, headers)
    assert len(candidates) == 2
    assert {item["category"] for item in candidates} == {"profile", "rule"}
    assert {item["certainty"] for item in candidates} == {"inferred", "explicit"}


def test_suggest_mode_candidates_can_be_accepted_or_rejected(client, fake_models) -> None:
    headers = _register(client, "memory-suggest")
    course = _prepare_course(client, headers)
    _configure_model(client, headers)
    response = client.patch(
        "/api/v1/memory-settings", headers=headers, json={"mode": "suggest"}
    )
    assert response.status_code == 200, response.text

    def handler(call: dict) -> str:
        data = _extraction_input(call)
        for turn in data["turns"]:
            if "先看结论" in turn["user"]:
                return _proposal_response(
                    turn,
                    value="回答时喜欢先看结论",
                    evidence="更喜欢先看结论",
                )
            if "Python" in turn["user"]:
                return _proposal_response(
                    turn,
                    value="学习时习惯使用 Python",
                    evidence="习惯用 Python",
                )
        return "[]"

    fake_models.extraction_handler = handler
    first = _create_conversation(client, headers, course["id"])
    assert _send(client, headers, first["id"], "请记住：我在回答时更喜欢先看结论。").status_code == 200
    assert _memories(client, headers) == []
    candidates = _candidates(client, headers)
    assert len(candidates) == 1
    assert candidates[0]["action"] == "create"
    accepted = client.post(
        f"/api/v1/memory-candidates/{candidates[0]['id']}/decision",
        headers=headers,
        json={"decision": "accept"},
    )
    assert accepted.status_code == 200, accepted.text
    items = _memories(client, headers)
    assert [item["value"] for item in items] == ["回答时喜欢先看结论"]

    second = _create_conversation(client, headers, course["id"])
    assert _send(client, headers, second["id"], "请记住：我学习时习惯用 Python 做实验。").status_code == 200
    candidates = _candidates(client, headers)
    assert len(candidates) == 1
    rejected = client.post(
        f"/api/v1/memory-candidates/{candidates[0]['id']}/decision",
        headers=headers,
        json={"decision": "reject"},
    )
    assert rejected.status_code == 200, rejected.text
    assert [item["value"] for item in _memories(client, headers)] == ["回答时喜欢先看结论"]
    assert _candidates(client, headers) == []


def test_off_mode_skips_extraction_and_injection(client, fake_models) -> None:
    headers = _register(client, "memory-off")
    course = _prepare_course(client, headers)
    _configure_model(client, headers)
    response = client.patch(
        "/api/v1/memory-settings", headers=headers, json={"mode": "off"}
    )
    assert response.status_code == 200, response.text
    created = client.post(
        "/api/v1/memories",
        headers=headers,
        json={"category": "preference", "value": "回答时用中文", "scope": ""},
    )
    assert created.status_code == 201, created.text

    conversation = _create_conversation(client, headers, course["id"])
    response = _send(client, headers, conversation["id"], "等价类划分是什么？")
    assert response.status_code == 200, response.text
    assert fake_models.extraction_calls == []
    system_prompt = fake_models.chat_calls[-1]["messages"][0]["content"]
    assert "回答时用中文" not in system_prompt
    assert "用户的稳定画像" not in system_prompt


def test_manual_memory_versions_conflict_and_archive(client) -> None:
    headers = _register(client, "memory-manual")
    created = client.post(
        "/api/v1/memories",
        headers=headers,
        json={"category": "preference", "value": "回答先给结论", "scope": "软件测试"},
    )
    assert created.status_code == 201, created.text
    memory = created.json()
    assert memory["version"] == 1
    assert memory["scope"] == "软件测试"
    assert memory["status"] == "active"

    updated = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"expected_version": 1, "value": "回答先给结论，再解释"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["version"] == 2
    assert updated.json()["value"] == "回答先给结论，再解释"

    conflict = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"expected_version": 1, "value": "过期修改"},
    )
    assert conflict.status_code == 409

    versions = client.get(
        f"/api/v1/memories/{memory['id']}/versions", headers=headers
    )
    assert versions.status_code == 200, versions.text
    assert [item["version"] for item in versions.json()["items"]] == [2, 1]

    archived = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"expected_version": 2, "status": "archived"},
    )
    assert archived.status_code == 200, archived.text
    assert archived.json()["status"] == "archived"
    assert archived.json()["version"] == 3
    profile = client.get("/api/v1/memories/profile", headers=headers).json()
    assert profile == {"facts": [], "behavior": []}

    restored = client.patch(
        f"/api/v1/memories/{memory['id']}",
        headers=headers,
        json={"expected_version": 3, "status": "active"},
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["status"] == "active"
    assert restored.json()["version"] == 4


def test_memory_resources_are_isolated_between_users(client) -> None:
    owner = _register(client, "memory-owner")
    stranger = _register(client, "memory-stranger")
    created = client.post(
        "/api/v1/memories",
        headers=owner,
        json={"category": "profile", "value": "我在准备软件测试考试", "scope": ""},
    )
    assert created.status_code == 201, created.text
    memory_id = created.json()["id"]

    assert _memories(client, stranger) == []
    assert client.get(
        f"/api/v1/memories/{memory_id}/versions", headers=stranger
    ).status_code == 404
    assert client.patch(
        f"/api/v1/memories/{memory_id}",
        headers=stranger,
        json={"expected_version": 1, "value": "越权修改"},
    ).status_code == 404
    assert client.get("/api/v1/memory-settings", headers=stranger).json() == {"mode": "auto"}


def test_memory_update_candidate_targets_existing_memory(client, fake_models) -> None:
    headers = _register(client, "memory-update")
    course = _prepare_course(client, headers)
    _configure_model(client, headers)
    first = client.post(
        "/api/v1/memories",
        headers=headers,
        json={"category": "preference", "value": "回答时先看结论", "scope": ""},
    )
    assert first.status_code == 201, first.text
    target = first.json()

    def handler(call: dict) -> str:
        data = _extraction_input(call)
        related = data["related_memories"]
        for item in related:
            if item["value"] == "回答时先看结论":
                turn = data["turns"][-1]
                return _proposal_response(
                    turn,
                    action="update",
                    category="preference",
                    value="回答时先看结论，再解释原因",
                    evidence="再解释原因",
                    target_id=item["id"],
                    base_version=item["version"],
                )
        return "[]"

    fake_models.extraction_handler = handler
    conversation = _create_conversation(client, headers, course["id"])
    assert _send(client, headers, conversation["id"], "请记住：以后回答除了先看结论，再解释原因。").status_code == 200
    candidates = _candidates(client, headers)
    assert len(candidates) == 1
    assert candidates[0]["action"] == "update"
    assert candidates[0]["target_id"] == target["id"]
    accepted = client.post(
        f"/api/v1/memory-candidates/{candidates[0]['id']}/decision",
        headers=headers,
        json={"decision": "accept"},
    )
    assert accepted.status_code == 200, accepted.text
    items = _memories(client, headers)
    assert len(items) == 1
    assert items[0]["value"] == "回答时先看结论，再解释原因"
    assert items[0]["version"] == 2


def test_scoped_memory_only_applies_to_matching_course(client, fake_models) -> None:
    headers = _register(client, "memory-scope")
    testing_course = _prepare_course(client, headers, "软件测试")
    engineering_course = _prepare_course(client, headers, "软件工程")
    _configure_model(client, headers)
    created = client.post(
        "/api/v1/memories",
        headers=headers,
        json={
            "category": "preference",
            "value": "在软件测试课程里，回答先列测试步骤",
            "scope": "软件测试",
        },
    )
    assert created.status_code == 201, created.text

    testing_chat = _create_conversation(client, headers, testing_course["id"])
    assert _send(client, headers, testing_chat["id"], "等价类划分是什么？").status_code == 200
    testing_prompt = fake_models.chat_calls[-1]["messages"][0]["content"]
    assert "在软件测试课程里，回答先列测试步骤" in testing_prompt

    engineering_chat = _create_conversation(client, headers, engineering_course["id"])
    assert _send(client, headers, engineering_chat["id"], "等价类划分是什么？").status_code == 200
    engineering_prompt = fake_models.chat_calls[-1]["messages"][0]["content"]
    assert "在软件测试课程里，回答先列测试步骤" not in engineering_prompt
