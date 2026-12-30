import json
import uuid

MARKDOWN = (
    "# 等价类划分\n"
    "等价类划分是一种黑盒测试方法。它把输入域划分为若干等价类，并从每个等价类中选取代表性数据。\n\n"
    "# 边界值测试\n"
    "边界值测试关注输入域的边界，是等价类划分的补充。\n"
)
QUESTION = "等价类划分是什么？"
SECRET_KEY = "sk-test-secret-value"


def _register(client, prefix: str):
    email = f"{prefix}-{uuid.uuid4().hex[:8]}@example.com"
    response = client.post(
        "/api/v1/auth/register",
        json={"email": email, "password": "test-password-123"},
    )
    assert response.status_code == 201, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def _create_course(client, headers, title: str = "软件测试") -> dict:
    response = client.post(
        "/api/v1/courses",
        headers=headers,
        json={"title": title, "description": "MVP integration test"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload_markdown(
    client, headers, course_id: int, filename: str = "软件测试.md", content: str = MARKDOWN
):
    return client.post(
        f"/api/v1/courses/{course_id}/documents",
        headers=headers,
        files={"file": (filename, content.encode("utf-8"), "text/markdown")},
    )


def _configure_model(client, headers, key: str = SECRET_KEY):
    response = client.put(
        "/api/v1/model-settings",
        headers=headers,
        json={
            "base_url": "https://example.com/v1",
            "model": "fake-chat",
            "api_key": key,
        },
    )
    assert response.status_code == 200, response.text
    return response


def _sse_events(text: str) -> list[tuple[str, dict]]:
    events: list[tuple[str, dict]] = []
    for block in text.split("\n\n"):
        if not block.strip():
            continue
        event = "message"
        data_lines: list[str] = []
        for line in block.splitlines():
            if line.startswith("event:"):
                event = line[6:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].strip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
    return events


def _create_conversation(client, headers, course_id: int) -> dict:
    response = client.post(
        f"/api/v1/courses/{course_id}/conversations",
        headers=headers,
        json={},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_mvp_flow_with_hybrid_chat_and_citations(client, fake_models) -> None:
    headers = _register(client, "flow")
    course = _create_course(client, headers)
    upload = _upload_markdown(client, headers, course["id"])
    assert upload.status_code == 202, upload.text

    documents = client.get(
        f"/api/v1/courses/{course['id']}/documents", headers=headers
    ).json()
    assert len(documents) == 1
    assert documents[0]["status"] == "ready", documents[0]
    assert documents[0]["chunk_count"] >= 2

    saved = _configure_model(client, headers)
    assert SECRET_KEY not in saved.text
    model_view = client.get("/api/v1/model-settings", headers=headers)
    assert model_view.status_code == 200
    assert model_view.json()["has_api_key"] is True
    assert SECRET_KEY not in model_view.text

    conversation = _create_conversation(client, headers, course["id"])
    response = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": QUESTION},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    assert SECRET_KEY not in response.text
    events = _sse_events(response.text)
    answer = "".join(data["delta"] for event, data in events if event == "token")
    citations = next(data["citations"] for event, data in events if event == "citations")
    assert "[1]" in answer
    assert citations
    assert citations[0]["document_title"] == "软件测试.md"
    assert citations[0]["document_version"] == 1
    assert citations[0]["locator"].startswith("章节：")
    assert citations[0]["chunk_id"] > 0
    assert any(event == "done" for event, _ in events)

    assert len(fake_models.chat_calls) == 2  # round 1: tool call, round 2: grounded answer
    call = fake_models.chat_calls[-1]
    assert call["api_key"] == SECRET_KEY
    assert call["base_url"] == "https://example.com/v1"
    assert call["model"] == "fake-chat"
    assert call["max_tokens"] > 0
    assert call["messages"][0]["role"] == "system"
    assert "课程工具" in call["messages"][0]["content"]
    assert "软件测试.md" in call["messages"][0]["content"]
    assert call["messages"][-1]["role"] == "tool"  # tool results feed the next round
    assert "等价类划分" in call["messages"][-1]["content"]

    detail = client.get(
        f"/api/v1/conversations/{conversation['id']}", headers=headers
    ).json()
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["citations"] == citations
    assert detail["messages"][1]["tool_trace"][0]["name"] == "search_hybrid"
    assert detail["title"] == QUESTION

    fake_models.chat_calls.clear()
    second_question = "边界值测试关注什么？"
    second = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": second_question},
    )
    assert second.status_code == 200, second.text
    second_events = _sse_events(second.text)
    assert any(event == "done" for event, _ in second_events)
    assert len(fake_models.chat_calls) == 2
    history = [
        m for m in fake_models.chat_calls[0]["messages"]
        if m["role"] in ("user", "assistant") and not m.get("tool_calls")
    ]
    assert [message["role"] for message in history] == [
        "user",
        "assistant",
        "user",
    ]
    assert history[0]["content"] == QUESTION
    assert history[2]["content"] == second_question

    conversation_list = client.get(
        f"/api/v1/courses/{course['id']}/conversations", headers=headers
    ).json()
    assert len(conversation_list) == 1
    assert conversation_list[0]["title"] == QUESTION


def test_chat_without_ready_documents_uses_fallback_without_llm(client, fake_models) -> None:
    headers = _register(client, "fallback")
    course = _create_course(client, headers)
    _configure_model(client, headers)
    conversation = _create_conversation(client, headers, course["id"])
    response = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": "课程里讲了什么？"},
    )
    assert response.status_code == 200, response.text
    events = _sse_events(response.text)
    answer = "".join(data["delta"] for event, data in events if event == "token")
    assert "还没有已完成解析的文档" in answer
    assert fake_models.chat_calls == []
    assert next(data["citations"] for event, data in events if event == "citations") == []
    detail = client.get(
        f"/api/v1/conversations/{conversation['id']}", headers=headers
    ).json()
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["citations"] == []


def test_chat_requires_user_model_configuration(client) -> None:
    headers = _register(client, "no-model")
    course = _create_course(client, headers)
    conversation = _create_conversation(client, headers, course["id"])
    response = client.post(
        f"/api/v1/conversations/{conversation['id']}/messages",
        headers=headers,
        json={"content": QUESTION},
    )
    assert response.status_code == 409
    assert "配置对话模型" in response.text
    detail = client.get(
        f"/api/v1/conversations/{conversation['id']}", headers=headers
    ).json()
    assert detail["messages"] == []


def test_multiple_conversations_per_course_are_isolated(client, fake_models) -> None:
    headers = _register(client, "multi")
    course = _create_course(client, headers)
    _configure_model(client, headers)
    first = _create_conversation(client, headers, course["id"])
    second = _create_conversation(client, headers, course["id"])
    for conversation_id, content in (
        (first["id"], "第一会话的问题"),
        (second["id"], "第二会话的问题"),
    ):
        response = client.post(
            f"/api/v1/conversations/{conversation_id}/messages",
            headers=headers,
            json={"content": content},
        )
        assert response.status_code == 200, response.text
    assert fake_models.chat_calls == []
    first_detail = client.get(
        f"/api/v1/conversations/{first['id']}", headers=headers
    ).json()
    second_detail = client.get(
        f"/api/v1/conversations/{second['id']}", headers=headers
    ).json()
    assert [message["content"] for message in first_detail["messages"] if message["role"] == "user"] == [
        "第一会话的问题"
    ]
    assert [message["content"] for message in second_detail["messages"] if message["role"] == "user"] == [
        "第二会话的问题"
    ]
    assert first_detail["title"] == "第一会话的问题"
    assert second_detail["title"] == "第二会话的问题"
    conversations = client.get(
        f"/api/v1/courses/{course['id']}/conversations", headers=headers
    ).json()
    assert {conversation["id"] for conversation in conversations} == {first["id"], second["id"]}


def test_resources_are_isolated_between_users(client, fake_models) -> None:
    owner = _register(client, "owner")
    stranger = _register(client, "stranger")
    course = _create_course(client, owner)
    upload = _upload_markdown(client, owner, course["id"])
    assert upload.status_code == 202, upload.text
    document = client.get(
        f"/api/v1/courses/{course['id']}/documents", headers=owner
    ).json()[0]
    owner_conversation = _create_conversation(client, owner, course["id"])
    _configure_model(client, owner)

    assert client.get(f"/api/v1/courses/{course['id']}", headers=stranger).status_code == 404
    assert (
        client.get(f"/api/v1/courses/{course['id']}/documents", headers=stranger).status_code
        == 404
    )
    assert _upload_markdown(client, stranger, course["id"]).status_code == 404
    assert (
        client.post(
            f"/api/v1/courses/{course['id']}/conversations",
            headers=stranger,
            json={},
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/v1/conversations/{owner_conversation['id']}", headers=stranger
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/conversations/{owner_conversation['id']}/messages",
            headers=stranger,
            json={"content": QUESTION},
        ).status_code
        == 404
    )
    assert (
        client.post(
            f"/api/v1/documents/{document['id']}/retry", headers=stranger
        ).status_code
        == 404
    )
    stranger_settings = client.get("/api/v1/model-settings", headers=stranger)
    assert stranger_settings.status_code == 200
    assert stranger_settings.json()["configured"] is False


def test_failed_ingestion_can_be_retried(client, monkeypatch) -> None:
    from app.clients import embedding as embedding_client
    from app.clients.embedding import EmbeddingError

    attempts: list[int] = []

    def flaky_embed_texts(texts):
        attempts.append(len(texts))
        if len(attempts) == 1:
            raise EmbeddingError("Embedding 测试失败")
        return [[0.01] * 1024 for _ in texts]

    monkeypatch.setattr(embedding_client, "embed_texts", flaky_embed_texts)
    headers = _register(client, "retry")
    course = _create_course(client, headers)
    assert _upload_markdown(client, headers, course["id"]).status_code == 202
    documents = client.get(
        f"/api/v1/courses/{course['id']}/documents", headers=headers
    ).json()
    assert documents[0]["status"] == "failed"
    assert "Embedding 测试失败" in documents[0]["error"]

    retry = client.post(
        f"/api/v1/documents/{documents[0]['id']}/retry", headers=headers
    )
    assert retry.status_code == 202, retry.text
    documents = client.get(
        f"/api/v1/courses/{course['id']}/documents", headers=headers
    ).json()
    assert documents[0]["status"] == "ready", documents[0]
    assert documents[0]["chunk_count"] >= 2
    assert len(attempts) == 2


def test_model_settings_never_echo_key_and_can_be_cleared(client) -> None:
    headers = _register(client, "byok")
    initial = client.get("/api/v1/model-settings", headers=headers)
    assert initial.status_code == 200
    assert initial.json()["configured"] is False

    first = client.put(
        "/api/v1/model-settings",
        headers=headers,
        json={
            "base_url": "https://example.com/v1",
            "model": "fake-chat",
            "api_key": SECRET_KEY,
        },
    )
    assert first.status_code == 200, first.text
    assert SECRET_KEY not in first.text
    assert first.json()["has_api_key"] is True

    updated = client.put(
        "/api/v1/model-settings",
        headers=headers,
        json={"base_url": "https://example.com/v2", "model": "fake-chat-2"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["has_api_key"] is True
    assert updated.json()["model"] == "fake-chat-2"
    assert SECRET_KEY not in updated.text

    invalid = client.put(
        "/api/v1/model-settings",
        headers=headers,
        json={
            "base_url": "https://example.com/v1/responses",
            "model": "fake-chat",
            "api_key": SECRET_KEY,
        },
    )
    assert invalid.status_code == 422

    deleted = client.delete("/api/v1/model-settings", headers=headers)
    assert deleted.status_code == 204
    after = client.get("/api/v1/model-settings", headers=headers)
    assert after.status_code == 200
    assert after.json()["configured"] is False


def test_versions_and_retryable_delete(client, fake_models, monkeypatch):
    from app.clients import storage

    owner, other = _register(client, "versions"), _register(client, "other")
    course = _create_course(client, owner)["id"]
    url = f"/api/v1/courses/{course}/documents"
    first = _upload_markdown(client, owner, course).json()["id"]
    target = f"/api/v1/documents/{first}"

    def items():
        return client.get(url, headers=owner).json()

    def replace(data):
        return client.post(f"{url}?previous_id={first}", headers=owner,
                           files={"file": ("new.md", data)})

    assert replace(b"  ").status_code == 202
    assert items()[1]["is_current"]
    assert replace(b"# New\nNew material").status_code == 202
    assert [r["version"] for r in items()] == [3, 2, 1]
    assert [r["is_current"] for r in items()] == [True, False, False]
    assert client.post(target + "/activate", headers=other).status_code == 404
    assert client.delete(target, headers=other).status_code == 404
    assert client.post(target + "/activate", headers=owner).status_code == 200
    assert [r["is_current"] for r in items()] == [False, False, True]
    with monkeypatch.context() as patch:
        patch.setattr(storage, "remove_document", lambda key: 1 / 0)
        assert client.delete(target, headers=owner).status_code == 503
        assert all(r["deleting"] and not r["is_current"] for r in items())
    assert client.delete(target, headers=owner).status_code == 204
    assert items() == []


def test_study_flow(client, fake_models, monkeypatch):
    from app.api import chat

    owner, other = _register(client, "study"), _register(client, "stranger")
    course = _create_course(client, owner)["id"]
    doc = _upload_markdown(client, owner, course).json()
    _configure_model(client, owner)
    conv = _create_conversation(client, owner, course)["id"]
    url = f"/api/v1/conversations/{conv}"
    deck = f"/api/v1/courses/{course}/study"

    from app.clients.llm import ChatDelta

    async def stream(**kwargs):
        assert "用户本轮指定格式：小测" in kwargs["messages"][0]["content"]
        if not any(m.get("role") == "tool" for m in kwargs["messages"]):
            from app.clients.llm import ToolCallPart

            yield ChatDelta(tool_calls=(ToolCallPart(index=0, id="t1", name="read_document", arguments='{"document_id": %d}' % doc["id"]),))
            return
        yield ChatDelta(content="|题目|A|B|C|正解|解析|来源|\n|---|---|---|---|---|---|---|\n")
        yield ChatDelta(content="|等价类划分属于？|黑盒|白盒|灰盒|A|黑盒测试方法|[1]|")

    monkeypatch.setattr(chat, "stream_chat_completion", stream)
    res = client.post(url + "/messages", headers=owner, json={"content": QUESTION, "mode": "quiz"})
    item = dict(_sse_events(res.text))["done"]["items"][0]
    assert item["source"]["document_id"] == doc["id"]
    assert client.get(deck, headers=other).status_code == 404
    path = deck + "/" + str(item["id"])
    assert client.post(path, headers=other, json={"choice": 0}).status_code == 404
    assert client.post(path, headers=owner, json={"remembered": True}).status_code == 422
    assert not client.post(path, headers=owner, json={"choice": 1}).json()["mastered"]
    assert client.get(deck, headers=owner).json()[0]["mastered"] is False
    assert client.post(path, headers=owner, json={"choice": 0}).json()["mastered"]
    assert client.get(url, headers=owner).json()["messages"][1]["items"][0]["mastered"]
    assert client.delete(f"/api/v1/documents/{doc['id']}", headers=owner).status_code == 204
    assert client.get(deck, headers=owner).json() == []


def test_cards_require_mapped_sources():
    from app.study import parse_study

    card = "|问题|答案|来源|\n|---|---|---|\n|提问|回答|[1]|"
    assert not parse_study(card, [])
    assert parse_study(card, [{"index": 1}])[0]["correct"] is None
    assert not parse_study(card + "\n内容", [{"index": 1}])


def test_card_scope_follows_current_version(client, fake_models, monkeypatch):
    from app.api import chat

    owner = _register(client, "cards")
    course = _create_course(client, owner)["id"]
    other_course = _create_course(client, owner)["id"]
    doc = _upload_markdown(client, owner, course).json()["id"]
    _configure_model(client, owner)
    conv = _create_conversation(client, owner, course)["id"]
    url = f"/api/v1/conversations/{conv}"
    deck = f"/api/v1/courses/{course}/study"
    upload = f"/api/v1/courses/{course}/documents?previous_id={doc}"
    file = {"file": ("软件测试.md", b"# update\nCurrent material only")}

    from app.clients.llm import ChatDelta

    async def stream(**kwargs):
        from app.clients.llm import ToolCallPart

        if not any(m.get("role") == "tool" for m in kwargs["messages"]):
            yield ChatDelta(tool_calls=(ToolCallPart(index=0, id="t1", name="search_hybrid", arguments='{"query": "Current"}'),))
            return
        yield ChatDelta(content="|问题|答案|来源|\n|---|---|---|\n|提问|回答|[1]|")

    monkeypatch.setattr(chat, "stream_chat_completion", stream)

    def ask():
        response = client.post(url + "/messages", headers=owner, json={"content": QUESTION})
        return dict(_sse_events(response.text))["done"]["items"][0]

    card = ask()
    assert client.post(deck + f"/{card['id']}", headers=owner,
                       json={"remembered": False}).json() == {"mastered": False}
    assert client.post(f"/api/v1/courses/{other_course}/documents?previous_id={doc}",
                       files=file, headers=owner).status_code == 404
    assert client.post(upload, files=file, headers=owner).status_code == 202
    assert client.get(deck, headers=owner).json() == []
    assert ask()["source"]["document_version"] == 2
    assert client.post(f"/api/v1/documents/{doc}/activate", headers=owner).status_code == 200
    restored = client.get(deck, headers=owner).json()
    assert len(restored) == 1 and restored[0]["mastered"] is False
    assert ask()["source"]["document_version"] == 1

def test_visual_evidence_versions_and_access(client, fake_models, monkeypatch):
    import io
    from pathlib import Path
    from pptx import Presentation

    from app.clients import vision
    from app.agent.tools import EvidenceRegistry, ToolContext, build_default_toolbox
    from app.core.config import get_settings
    from app.db.connection import connect

    owner, other = _register(client, "reader"), _register(client, "stranger")
    course = _create_course(client, owner)["id"]
    settings = "/api/v1/model-settings/vision"
    config = {"base_url": "https://example.com/v1", "model": "test-vlm", "api_key": SECRET_KEY}
    saved = client.put(settings, headers=owner, json=config)
    assert saved.status_code == 200 and SECRET_KEY not in saved.text
    assert not client.get(settings, headers=other).json()["configured"]
    assert client.put(settings, headers=owner, json=dict(config, base_url="https://other.test",
                                                       api_key=None)).status_code == 422
    assert SECRET_KEY not in client.put(settings, headers=owner, json=dict(config, default_mode="bad")).text
    # Transcribed from the embedded image on slide 57, with no network model calls.
    original = Presentation(next((Path(__file__).resolve().parents[2] / "courseware").rglob("07*.pptx")))
    blob = next(s.image.blob for s in original.slides[56].shapes if s.shape_type == 13)
    deck, buf = Presentation(), io.BytesIO()
    deck.slides.add_slide(deck.slide_layouts[6]).shapes.add_picture(io.BytesIO(blob), 0, 0)
    deck.save(buf)
    calls = []

    def read(config, png, context):
        assert png.startswith(b"\x89PNG") and not context
        calls.append(png)
        return vision.Extraction(type="table", title="定义—使用",
                                 headers=["测试条件", "变量", "定义-使用对", "子路径", "测试覆盖项"],
                                 rows=[["TCOND10", "max", "5→8", "0,1,2,4,5,6,8", "TCOVER12"]])

    monkeypatch.setattr(vision, "recognize", read)
    url = f"/api/v1/courses/{course}/documents"
    response = client.post(url, headers=owner, files={"file": ("chart.pptx", buf.getvalue())})
    assert response.status_code == 202, response.text
    doc, = client.get(url, headers=owner).json()
    assert doc["status"] == "ready" and doc["vision_status"] == "complete", doc
    ctx = ToolContext(course, get_settings(), {doc["id"]: 1}, EvidenceRegistry())
    tools = build_default_toolbox()
    for name, args in [("search_keyword", {"keyword": "TCOVER12"}),
                       ("search_hybrid", {"query": "TCOVER12"}),
                       ("read_document", {"document_id": doc["id"]})]:
        output = tools.execute(name, args, ctx).content
        assert "TCOVER12" in output and "图片识别" in output and "[1]" in output
    item, = ctx.registry.contexts
    base = f"/api/v1/documents/{doc['id']}"
    image = base + f"/visuals/{item['visual_id']}"
    assert client.get(image, headers=owner).content == calls[0]
    assert client.get(image, headers=other).status_code == 404
    assert client.post(base + "/reparse", headers=other).status_code == 404
    _configure_model(client, owner)
    conv = _create_conversation(client, owner, course)
    chat_url = f"/api/v1/conversations/{conv['id']}"
    reply = client.post(chat_url + "/messages", headers=owner, json={"content": "TCOVER12?"})
    citation = next(data["citations"][0] for name, data in _sse_events(reply.text) if name == "citations")
    assert citation["visual_id"] == item["visual_id"] and "TCOND10" in citation["snippet"]
    assert client.post(base + "/reparse", headers=owner).status_code == 202
    new, old = client.get(url, headers=owner).json()
    assert new["is_current"] and not old["is_current"] and new["vision_stats"]["reused"] == 1
    assert len(calls) == 1
    assert client.get(image, headers=owner).status_code == 200
    assert client.get(f"/api/v1/documents/{new['id']}/visuals/{item['visual_id']}", headers=owner).status_code == 404
    with connect() as conn:
        assert conn.execute("SELECT count(*) AS n FROM document_visuals WHERE document_id=ANY(%s)",
                            ([new["id"], old["id"]],)).fetchone()["n"] == 2
    assert client.delete(base, headers=owner).status_code == 204
    assert client.get(image, headers=owner).status_code == 404
    assert client.get(chat_url, headers=owner).json()["messages"][-1]["citations"] == [citation]


def test_visual_budget_and_partial_version(client, fake_models, monkeypatch):
    import io
    from docx import Document
    from PIL import Image
    from app.clients import vision
    from app.core.config import get_settings

    owner = _register(client, "partial")
    course = _create_course(client, owner)["id"]
    _configure_model(client, owner)
    settings = "/api/v1/model-settings/vision"
    saved = client.put(settings, headers=owner, json={"reuse_chat": True})
    assert saved.status_code == 200 and saved.json()["model"] == "fake-chat" and SECRET_KEY not in saved.text
    monkeypatch.setattr(get_settings(), "vision_max_calls_per_document", 1)
    monkeypatch.setattr(vision, "recognize", lambda *_: vision.Extraction(type="text", text="可读内容"))
    doc = Document()
    doc.add_paragraph("原文")
    for color in ("red", "blue"):
        data = io.BytesIO()
        Image.new("RGB", (100, 100), color).save(data, "PNG")
        doc.add_picture(data)
    buf = io.BytesIO()
    doc.save(buf)
    url = f"/api/v1/courses/{course}/documents"
    first = client.post(url + "?vision_mode=basic", headers=owner, files={"file": ("notes.docx", buf.getvalue())})
    base = f"/api/v1/documents/{first.json()['id']}"
    assert client.post(base + "/reparse", headers=owner).status_code == 202
    new, old = client.get(url, headers=owner).json()
    assert new["vision_status"] == "partial" and old["is_current"] and not new["is_current"]
    assert new["vision_stats"]["calls"] == 1 and new["vision_stats"]["failed"] == 1
    assert client.post(base + "/reparse", headers=owner).status_code == 202
    third = client.get(url, headers=owner).json()[0]
    assert third["is_current"] and third["vision_stats"]["reused"] == 1
    assert client.delete(settings, headers=owner).status_code == 204
    assert client.post(base + "/reparse?vision_mode=smart", headers=owner).status_code == 409

def test_coarse_vision_fallback_keeps_unstructured_content(client, fake_models, monkeypatch):
    import io
    from docx import Document
    from PIL import Image
    from app.clients import vision
    from app.core.config import get_settings
    from app.db.connection import connect

    owner = _register(client, "coarse")
    course = _create_course(client, owner)["id"]
    _configure_model(client, owner)
    assert client.put("/api/v1/model-settings/vision", headers=owner,
                      json={"reuse_chat": True}).status_code == 200
    monkeypatch.setattr(get_settings(), "vision_max_concurrency", 1)
    attempts = []

    def strict(config, png, context):
        attempts.append("strict")
        raise vision.VisionError("视觉输出被截断，请提高输出上限", coarse=True)

    def coarse(config, png, context):
        attempts.append("coarse")
        assert png.startswith(b"\x89PNG")
        return vision.Extraction(type="text", text="伪代码：for i in n",
                                 uncertain=["仅粗略转写，未经结构化校验"])

    monkeypatch.setattr(vision, "recognize", strict)
    monkeypatch.setattr(vision, "recognize_coarse", coarse)
    doc = Document()
    doc.add_paragraph("原文")
    data = io.BytesIO()
    Image.new("RGB", (100, 100), "purple").save(data, "PNG")
    doc.add_picture(data)
    buf = io.BytesIO()
    doc.save(buf)
    url = f"/api/v1/courses/{course}/documents"
    assert client.post(url, headers=owner, files={"file": ("notes.docx", buf.getvalue())}).status_code == 202
    row, = client.get(url, headers=owner).json()
    assert attempts == ["strict", "coarse"]
    assert row["status"] == "ready" and row["vision_status"] == "partial"
    stats = row["vision_stats"]
    assert stats["calls"] == 2 and stats["failed"] == 1 and stats["recognized"] == 1
    assert any("粗略" in issue for issue in stats["issues"])
    with connect() as conn:
        kinds = [r["kind"] for r in conn.execute(
            "SELECT kind FROM chunks WHERE document_id=%s", (row["id"],)).fetchall()]
    assert "visual_uncertain" in kinds and "visual" not in kinds
    # A coarse result is not reused across versions; the next reparse retries strict first.
    attempts.clear()
    assert client.post(f"/api/v1/documents/{row['id']}/reparse", headers=owner).status_code == 202
    assert attempts == ["strict", "coarse"]
    # Fatal configuration errors do not trigger the coarse prompt.
    def fatal(config, png, context):
        attempts.append("fatal")
        raise vision.VisionError("视觉接口返回 HTTP 401", fatal=True)

    attempts.clear()
    monkeypatch.setattr(vision, "recognize", fatal)
    assert client.post(url, headers=owner, files={"file": ("other.docx", buf.getvalue())}).status_code == 202
    failed, = [d for d in client.get(url, headers=owner).json() if d["filename"] == "other.docx"]
    assert failed["vision_stats"]["calls"] == 1 and attempts == ["fatal"]


def test_interrupted_ingestion_retry_rejects_live_worker(client, fake_models):
    from app.db.connection import connect

    owner = _register(client, "interrupted")
    course = _create_course(client, owner)["id"]
    doc = _upload_markdown(client, owner, course).json()["id"]
    path = f"/api/v1/documents/{doc}/retry"
    with connect() as conn:
        conn.execute("""UPDATE documents SET is_current=false, status='processing',
                        updated_at=now()-interval '5 minutes' WHERE id=%s""", (doc,))
    with connect(autocommit=True) as guard:
        guard.execute("SELECT pg_advisory_lock(%s::bigint)", (-doc,))
        assert client.post(path, headers=owner).status_code == 409
    assert client.post(path, headers=owner).status_code == 202
    assert client.get(f"/api/v1/courses/{course}/documents", headers=owner).json()[0]["is_current"]


def test_bad_vision_key_stops_calls_preserves_text(client, fake_models, monkeypatch):
    import io
    from docx import Document
    from PIL import Image
    from app.clients import vision
    from app.core.config import get_settings

    owner = _register(client, "badvlm")
    course = _create_course(client, owner)["id"]
    _configure_model(client, owner)
    client.put("/api/v1/model-settings/vision", headers=owner, json={"reuse_chat": True})
    monkeypatch.setattr(get_settings(), "vision_max_concurrency", 1)
    calls = []

    def rejected(*args):
        calls.append(1)
        raise vision.VisionError("视觉接口返回 HTTP 401", fatal=True)

    monkeypatch.setattr(vision, "recognize", rejected)
    doc = Document()
    doc.add_paragraph("保留原文")
    for color in ("white", "green", "orange"):
        data = io.BytesIO()
        Image.new("RGB", (100, 100), color).save(data, "PNG")
        doc.add_picture(data)
    buf = io.BytesIO()
    doc.save(buf)
    url = f"/api/v1/courses/{course}/documents"
    assert client.post(url, headers=owner, files={"file": ("notes.docx", buf.getvalue())}).status_code == 202
    row, = client.get(url, headers=owner).json()
    assert row["status"] == "ready" and row["vision_status"] == "partial"
    assert row["vision_stats"]["failed"] == 3 and len(calls) == 1
    assert SECRET_KEY not in str(row)
