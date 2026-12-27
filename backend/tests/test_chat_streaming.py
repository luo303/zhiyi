import asyncio
import json
import threading
import time

import httpx2
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, StreamingResponse

from app.clients import embedding as embedding_client, search as search_client
from app.db.connection import connect
from app.main import create_app

from test_integration_mvp import (
    QUESTION,
    _create_conversation,
    _create_course,
    _register,
    _sse_events,
    _upload_markdown,
)


def _seed_chunk(course_id: int, content: str) -> None:
    """Insert a ready document/chunk directly without calling platform Embedding."""
    with connect() as conn:
        row = conn.execute(
            """INSERT INTO documents (course_id, filename, content_type, size_bytes, object_key, status, is_current, version, chunk_count)
               VALUES (%s, '软件测试.md', 'text/markdown', 100, %s, 'ready', true, 1, 1) RETURNING id""",
            (course_id, f"test-{course_id}-{time.time_ns()}.md"),
        ).fetchone()
        doc_id = row["id"]
        ch = conn.execute(
            """INSERT INTO chunks (document_id, course_id, seq, content, locator)
               VALUES (%s, %s, 0, %s, '章节：等价类划分') RETURNING id""",
            (doc_id, course_id, content),
        ).fetchone()
        chunk_id = ch["id"]
    search_client.ensure_index()
    search_client.index_chunks(
        [
            {
                "chunk_id": chunk_id,
                "course_id": course_id,
                "document_id": doc_id,
                "document_title": "软件测试.md",
                "locator": "章节：等价类划分",
                "content": content,
                "embedding": [0.01] * 1024,
            }
        ]
    )


def _start_server(app) -> tuple[uvicorn.Server, threading.Thread, int]:
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error", access_log=False)
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 5
    while not server.started and time.time() < deadline:
        time.sleep(0.02)
    port = server.servers[0].sockets[0].getsockname()[1]
    return server, thread, port


def _count_completed_extractions(conversation_id: int) -> int:
    with connect() as conn:
        row = conn.execute(
            """
            SELECT count(*) AS n FROM memory_extractions e
            JOIN messages m ON m.id = e.message_id
            WHERE m.conversation_id = %s
            """,
            (conversation_id,),
        ).fetchone()
    return int(row["n"])


@pytest.mark.parametrize("scenario", ["reasoning_and_answer", "stopped_partial"])
def test_chat_streaming_reasoning_disconnect_and_memory_boundary(
    integration_env, monkeypatch, scenario
) -> None:
    """Run real uvicorn servers to verify thinking deltas and TCP disconnect semantics."""
    monkeypatch.setattr(embedding_client, 'embed_query', lambda text: [0.01] * 1024)
    monkeypatch.setattr(embedding_client, 'embed_texts', lambda texts: [[0.01] * 1024 for _ in texts])
    up_app = FastAPI()
    upstream_closed = threading.Event()
    upstream_request_bodies: list[dict] = []

    @up_app.post("/v1/chat/completions")
    async def fake_llm(body: dict, request: Request):
        upstream_request_bodies.append(body)
        if not body.get("stream"):
            return JSONResponse(
                {"choices": [{"message": {"role": "assistant", "content": "[]"}}]}
            )

        async def gen():
            try:
                has_tool = any(m.get("role") == "tool" for m in body["messages"])
                if not has_tool:
                    assert body.get("tools"), "first round should carry tool schemas"
                    pieces = [
                        {"choices": [{"delta": {"reasoning_content": "先分析"}}]},
                        {"choices": [{"delta": {"reasoning_content": "等价类[9]。"}}]},
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_s1",
                                                "type": "function",
                                                "function": {
                                                    "name": "search_keyword",
                                                    "arguments": json.dumps({"keyword": "等价类", "limit": 3}),
                                                },
                                            }
                                        ]
                                    }
                                }
                            ]
                        },
                    ]
                    for item in pieces:
                        yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                    yield "data: [DONE]\n\n"
                    return
                pieces = [
                    {"choices": [{"delta": {"content": "等价类"}}]},
                    {"choices": [{"delta": {"content": "划分[1]。"}}]},
                ]
                for item in pieces:
                    yield f"data: {json.dumps(item, ensure_ascii=False)}\n\n"
                for index in range(100):
                    if await request.is_disconnected():
                        upstream_closed.set()
                        return
                    await asyncio.sleep(0.03)
                    payload = {"choices": [{"delta": {"content": f"续写{index}"}}]}
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except BaseException:
                upstream_closed.set()
                raise

        return StreamingResponse(gen(), media_type="text/event-stream")

    up_server, up_thread, up_port = _start_server(up_app)
    api_server, api_thread, api_port = _start_server(create_app())
    conv = None
    owner = None
    try:
        base = f"http://127.0.0.1:{api_port}/api/v1"
        with httpx2.Client(base_url=base, timeout=20) as http:
            reg = http.post(
                "/auth/register",
                json={
                    "email": f"stream-{scenario}-{time.time_ns()}@example.com",
                    "password": "Password123!",
                },
            )
            assert reg.status_code == 201, reg.text
            owner = {"Authorization": f"Bearer {reg.json()['access_token']}"}
            course = http.post(
                "/courses", headers=owner, json={"title": "软件测试", "description": ""}
            ).json()
            _seed_chunk(course["id"], "# 等价类划分\n等价类划分是一种黑盒测试方法。")
            conv = http.post(
                f"/courses/{course['id']}/conversations", headers=owner, json={}
            ).json()["id"]
            saved = http.put(
                "/model-settings",
                headers=owner,
                json={
                    "base_url": f"http://127.0.0.1:{up_port}/v1",
                    "model": "fake-reasoner",
                    "api_key": "sk-local-test",
                },
            )
            assert saved.status_code == 200, saved.text

            url = f"/conversations/{conv}/messages"
            if scenario == "reasoning_and_answer":
                r = http.post(url, headers=owner, json={"content": QUESTION})
                assert r.status_code == 200, r.text
                events = _sse_events(r.text)
                names = [n for n, _ in events]
                assert "user" in names and "status" in names
                assert "sources" in names and "reasoning" in names and "done" in names
                assert names.index("user") < names.index("token")
                user_event = next(d for n, d in events if n == "user")
                detail = http.get(f"/conversations/{conv}", headers=owner).json()
                assert detail["messages"][0]["id"] == user_event["message_id"]
                assert detail["messages"][0]["role"] == "user"
                stage_values = [d["stage"] for n, d in events if n == "status"]
                assert stage_values[0] == "retrieving"
                assert "thinking" in stage_values and "writing" in stage_values
                assert names.index("reasoning") < names.index("token")
                reasoning = "".join(d["delta"] for n, d in events if n == "reasoning")
                answer = "".join(d["delta"] for n, d in events if n == "token")
                assert reasoning == "先分析等价类[9]。"
                assert answer.startswith("等价类划分[1]。")
                done = next(d for n, d in events if n == "done")
                assert {c["index"] for c in done["citations"]} == {1}
                assert done["status"] == "completed"
                assert [t["name"] for t in done["tool_trace"]] == ["search_keyword"]
                assert done["tool_trace"][0]["status"] == "done"
                assert done["reasoning_ms"] >= 0 and done["elapsed_ms"] >= 0

                detail = http.get(f"/conversations/{conv}", headers=owner).json()
                assistant = detail["messages"][1]
                assert assistant["reasoning"] == reasoning
                assert assistant["status"] == "completed"
                assert assistant["content"] == answer
                assert assistant["tool_trace"] == done["tool_trace"]
                assert assistant["reasoning_ms"] == done["reasoning_ms"]
                assert assistant["reasoning_ms"] > 0

                # Next turn's prompt must not contain previous reasoning text.
                http.post(url, headers=owner, json={"content": "再问一次"})
                chat_bodies = [b for b in upstream_request_bodies if b.get("stream")]
                sent_msgs = chat_bodies[-1]["messages"]
                assert all("先分析" not in str(m.get("content") or "") for m in sent_msgs)
                assert any("课程工具" in str(m.get("content") or "") for m in sent_msgs if m["role"] == "system")

                # Completed answers trigger memory extraction.
                deadline = time.time() + 10
                while time.time() < deadline:
                    if _count_completed_extractions(conv) >= 2:
                        break
                    time.sleep(0.1)
                assert _count_completed_extractions(conv) == 2
            else:
                with http.stream("POST", url, headers=owner, json={"content": QUESTION}) as r:
                    assert r.status_code == 200
                    seen_tokens = 0
                    for line in r.iter_lines():
                        if line.startswith("event: token"):
                            seen_tokens += 1
                            if seen_tokens >= 2:
                                break

                deadline = time.time() + 5
                while not upstream_closed.is_set() and time.time() < deadline:
                    time.sleep(0.05)
                assert upstream_closed.is_set(), "客户端断开后上游 LLM 连接未关闭"

                deadline = time.time() + 5
                stopped_row = None
                while time.time() < deadline:
                    with connect() as conn:
                        row = conn.execute(
                            """
                            SELECT status, content, reasoning FROM messages
                            WHERE conversation_id=%s AND role='assistant'
                            ORDER BY id DESC LIMIT 1
                            """,
                            (conv,),
                        ).fetchone()
                    if row and row["status"] == "stopped":
                        stopped_row = row
                        break
                    time.sleep(0.05)
                assert stopped_row is not None, "停止后部分回答未落库"
                assert stopped_row["content"].startswith("等价类")
                assert "先分析" in stopped_row["reasoning"]

                time.sleep(0.8)
                assert _count_completed_extractions(conv) == 0
    finally:
        api_server.should_exit = True
        up_server.should_exit = True
        api_thread.join(timeout=5)
        up_thread.join(timeout=5)


def test_chat_agent_multi_round_tool_events_and_trace(integration_env, monkeypatch) -> None:
    """Real SSE end-to-end: native tool_calls fragments -> tool execution -> grounded answer."""
    monkeypatch.setattr(embedding_client, "embed_query", lambda text: [0.01] * 1024)
    up_app = FastAPI()
    closed_seen = threading.Event()
    round_bodies: list[dict] = []

    @up_app.post("/v1/chat/completions")
    async def fake_llm(body: dict, request: Request):
        if not body.get("stream"):
            return JSONResponse({"choices": [{"message": {"role": "assistant", "content": "[]"}}]})
        round_bodies.append(body)

        async def gen():
            try:
                has_tool = any(m.get("role") == "tool" for m in body["messages"])
                if not has_tool:
                    assert body.get("tools"), "first round should carry tool schemas"
                    chunks = [
                        {"choices": [{"delta": {"content": "我先查一下术语。"}}]},
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "id": "call_kw_1",
                                                "type": "function",
                                                "function": {"name": "search_keyword", "arguments": '{"key'},
                                            }
                                        ]
                                    }
                                }
                            ]
                        },
                        {
                            "choices": [
                                {
                                    "delta": {
                                        "tool_calls": [
                                            {
                                                "index": 0,
                                                "function": {"arguments": 'word": "等价类", "limit": 3}'},
                                            }
                                        ]
                                    }
                                }
                            ]
                        },
                    ]
                    for c in chunks:
                        yield f"data: {json.dumps(c, ensure_ascii=False)}\n\n"
                    yield "data: [DONE]\n\n"
                    return

                tool_msgs = [m for m in body["messages"] if m.get("role") == "tool"]
                assert tool_msgs and "等价类" in tool_msgs[-1]["content"]
                for piece in ("等价类划分是黑盒测试方法", "[1]。", "【1】"):
                    yield f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]}, ensure_ascii=False)}\n\n"
                yield "data: [DONE]\n\n"
            except BaseException:
                closed_seen.set()
                raise

        return StreamingResponse(gen(), media_type="text/event-stream")

    up_server, up_thread, up_port = _start_server(up_app)
    api_server, api_thread, api_port = _start_server(create_app())
    try:
        base = f"http://127.0.0.1:{api_port}"
        with httpx2.Client(base_url=base, timeout=20) as http:
            headers = _register(http, "agent-multi")
            course = _create_course(http, headers)
            _seed_chunk(course["id"], "# 等价类划分\n等价类划分是一种黑盒测试方法。")
            conv = _create_conversation(http, headers, course["id"])["id"]
            saved = http.put(
                "/api/v1/model-settings",
                headers=headers,
                json={"base_url": f"http://127.0.0.1:{up_port}/v1", "model": "fake-tools", "api_key": "sk-x"},
            )
            assert saved.status_code == 200, saved.text
            r = http.post(f"/api/v1/conversations/{conv}/messages", headers=headers, json={"content": QUESTION})
            assert r.status_code == 200, r.text
            events = _sse_events(r.text)
            tool_events = [d for n, d in events if n == "tool"]
            assert [t["status"] for t in tool_events] == ["running", "done"]
            assert tool_events[0]["name"] == "search_keyword"
            assert tool_events[1]["label"] == "精确关键词查找"
            assert "等价类" in tool_events[0]["detail"]

            names = [n for n, _ in events]
            assert "sources" in names and "citations" in names and "done" in names
            assert names.index("tool") < names.index("sources") < names.index("token")

            answer = "".join(d["delta"] for n, d in events if n == "token")
            reasoning = "".join(d["delta"] for n, d in events if n == "reasoning")
            assert answer == "等价类划分是黑盒测试方法[1]。【1】"
            assert "我先查一下术语。" in reasoning  # tool-round preamble routed to thinking

            done = next(d for n, d in events if n == "done")
            assert {c["index"] for c in done["citations"]} == {1}
            assert len(done["tool_trace"]) == 1 and done["tool_trace"][0]["status"] == "done"
            assert done["tool_trace"][0]["duration_ms"] >= 0

            detail = http.get(f"/api/v1/conversations/{conv}", headers=headers).json()
            msg = detail["messages"][1]
            assert msg["tool_trace"] == done["tool_trace"]
            assert msg["citations"] == done["citations"]

            # Tool trace and tool messages from previous turns never enter next turn's prompt.
            http.post(f"/api/v1/conversations/{conv}/messages", headers=headers, json={"content": "换个角度再问"})
            next_msgs = round_bodies[-2]["messages"]
            current_idx = next(
                i for i, m in enumerate(next_msgs)
                if m["role"] == "user" and m.get("content") == "换个角度再问"
            )
            prior = next_msgs[:current_idx]
            assert prior  # system + previous user/assistant turns
            assert all("tool_calls" not in m for m in prior)
            assert all(m["role"] != "tool" for m in prior)
            assert all("我先查一下术语。" not in str(m.get("content") or "") for m in prior)
            assert prior[-2]["role"] == "user" and prior[-1]["role"] == "assistant"
    finally:
        api_server.should_exit = True
        up_server.should_exit = True
        api_thread.join(timeout=5)
        up_thread.join(timeout=5)


def test_chat_agent_tool_trace_records_reasoning_offset(integration_env, monkeypatch) -> None:
    """Each tool call records its first-seen reasoning character offset for timeline interleaving."""
    monkeypatch.setattr(embedding_client, "embed_query", lambda text: [0.01] * 1024)
    up_app = FastAPI()
    round_bodies: list[dict] = []

    @up_app.post("/v1/chat/completions")
    async def fake_llm(body: dict, request: Request):
        if not body.get("stream"):
            return JSONResponse({"choices": [{"message": {"role": "assistant", "content": "[]"}}]})
        round_bodies.append(body)

        async def gen():
            tool_rounds = sum(1 for m in body["messages"] if m.get("role") == "tool")
            if tool_rounds == 0:
                events = [
                    {"choices": [{"delta": {"content": "先看有哪些资料"}}]},
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_list",
                                            "type": "function",
                                            "function": {
                                                "name": "list_documents",
                                                "arguments": "{}",
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    },
                ]
            elif tool_rounds == 1:
                # Two parallel calls after the second preamble: both share the same offset.
                events = [
                    {"choices": [{"delta": {"content": "并行读取细节"}}]},
                    {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "call_kw",
                                            "type": "function",
                                            "function": {
                                                "name": "search_keyword",
                                                "arguments": '{"keyword": "等价类"}',
                                            },
                                        },
                                        {
                                            "index": 1,
                                            "id": "call_hybrid",
                                            "type": "function",
                                            "function": {
                                                "name": "search_hybrid",
                                                "arguments": '{"query": "等价类"}',
                                            },
                                        },
                                    ]
                                }
                            }
                        ]
                    },
                ]
            else:
                events = [
                    {"choices": [{"delta": {"content": "等价类划分是黑盒测试方法[1]。"}}]},
                ]
            for c in events:
                yield f"data: {json.dumps(c, ensure_ascii=False)}\n\n"
            yield "data: [DONE]\n\n"

        return StreamingResponse(gen(), media_type="text/event-stream")

    up_server, up_thread, up_port = _start_server(up_app)
    api_server, api_thread, api_port = _start_server(create_app())
    try:
        base = f"http://127.0.0.1:{api_port}"
        with httpx2.Client(base_url=base, timeout=20) as http:
            headers = _register(http, "agent-offset")
            course = _create_course(http, headers)
            _seed_chunk(course["id"], "# 等价类划分\n等价类划分是一种黑盒测试方法。")
            conv = _create_conversation(http, headers, course["id"])["id"]
            saved = http.put(
                "/api/v1/model-settings",
                headers=headers,
                json={"base_url": f"http://127.0.0.1:{up_port}/v1", "model": "fake-tools", "api_key": "sk-x"},
            )
            assert saved.status_code == 200, saved.text
            r = http.post(f"/api/v1/conversations/{conv}/messages", headers=headers, json={"content": QUESTION})
            assert r.status_code == 200, r.text
            events = _sse_events(r.text)

            tool_events = [d for n, d in events if n == "tool"]
            first_len = len("先看有哪些资料")
            second_len = len("先看有哪些资料\n并行读取细节")
            assert [(t["call_id"], t["status"], t["reasoning_chars"]) for t in tool_events] == [
                ("call_list", "running", first_len),
                ("call_list", "done", first_len),
                ("call_kw", "running", second_len),
                ("call_kw", "done", second_len),
                ("call_hybrid", "running", second_len),
                ("call_hybrid", "done", second_len),
            ]

            done = next(d for n, d in events if n == "done")
            reasoning = done["reasoning"]
            assert reasoning[:done["tool_trace"][0]["reasoning_chars"]] == "先看有哪些资料"
            assert reasoning[:done["tool_trace"][1]["reasoning_chars"]] == "先看有哪些资料\n并行读取细节"
            assert done["tool_trace"][1]["reasoning_chars"] == done["tool_trace"][2]["reasoning_chars"]

            detail = http.get(f"/api/v1/conversations/{conv}", headers=headers).json()
            assert detail["messages"][1]["tool_trace"] == done["tool_trace"]
    finally:
        api_server.should_exit = True
        up_server.should_exit = True
        api_thread.join(timeout=5)
        up_thread.join(timeout=5)


def test_chat_agent_disconnect_in_final_round_closes_upstream_and_keeps_tool_trace(
    integration_env, monkeypatch
) -> None:
    monkeypatch.setattr(embedding_client, "embed_query", lambda text: [0.01] * 1024)
    up_app = FastAPI()
    upstream_closed = threading.Event()

    @up_app.post("/v1/chat/completions")
    async def fake_llm(body: dict, request: Request):
        if not body.get("stream"):
            return JSONResponse({"choices": [{"message": {"role": "assistant", "content": "[]"}}]})

        async def gen():
            try:
                has_tool = any(m.get("role") == "tool" for m in body["messages"])
                if not has_tool:
                    tc = {
                        "choices": [
                            {
                                "delta": {
                                    "tool_calls": [
                                        {
                                            "index": 0,
                                            "id": "c1",
                                            "type": "function",
                                            "function": {
                                                "name": "read_document",
                                                "arguments": json.dumps({"document_id": 1}),
                                            },
                                        }
                                    ]
                                }
                            }
                        ]
                    }
                    # Any valid current document id works; fetch via prompt overview is unnecessary here.
                    docs_prompt = body["messages"][0]["content"]
                    import re as _re

                    m = _re.search(r"document_id=(\d+)", docs_prompt)
                    doc_id = int(m.group(1)) if m else 1
                    tc["choices"][0]["delta"]["tool_calls"][0]["function"]["arguments"] = json.dumps(
                        {"document_id": doc_id, "limit": 2}
                    )
                    yield f"data: {json.dumps(tc, ensure_ascii=False)}\n\n"
                    yield "data: [DONE]\n\n"
                    return

                for piece in ("# 复习提纲\n", "第一节：等价类划分[1]\n", "继续展开内容……\n"):
                    yield f"data: {json.dumps({'choices': [{'delta': {'content': piece}}]}, ensure_ascii=False)}\n\n"
                for index in range(200):
                    if await request.is_disconnected():
                        upstream_closed.set()
                        return
                    await asyncio.sleep(0.02)
                    payload = {"choices": [{"delta": {"content": f"更多{index}"}}]}
                    yield f"data: {json.dumps(payload, ensure_ascii=False)}\n\n"
            except BaseException:
                upstream_closed.set()
                raise

        return StreamingResponse(gen(), media_type="text/event-stream")

    up_server, up_thread, up_port = _start_server(up_app)
    api_server, api_thread, api_port = _start_server(create_app())
    conv = None
    try:
        base = f"http://127.0.0.1:{api_port}"
        with httpx2.Client(base_url=base, timeout=20) as http:
            headers = _register(http, "agent-stop")
            course = _create_course(http, headers)
            _seed_chunk(course["id"], "# 等价类划分\n等价类划分是一种黑盒测试方法。")
            conv = _create_conversation(http, headers, course["id"])["id"]
            saved = http.put(
                "/api/v1/model-settings",
                headers=headers,
                json={"base_url": f"http://127.0.0.1:{up_port}/v1", "model": "fake-stop", "api_key": "sk-x"},
            )
            assert saved.status_code == 200, saved.text
            url = f"/api/v1/conversations/{conv}/messages"
            with http.stream("POST", url, headers=headers, json={"content": "帮助我复习软件测试"}) as r:
                assert r.status_code == 200
                seen_tokens = 0
                for line in r.iter_lines():
                    if line.startswith("event: token"):
                        seen_tokens += 1
                        if seen_tokens >= 2:
                            break

            deadline = time.time() + 5
            while not upstream_closed.is_set() and time.time() < deadline:
                time.sleep(0.05)
            assert upstream_closed.is_set(), "客户端断开后上游 LLM 连接未关闭"

            deadline = time.time() + 5
            stopped_row = None
            while time.time() < deadline:
                with connect() as conn:
                    row = conn.execute(
                        """
                        SELECT status, content, tool_trace FROM messages
                        WHERE conversation_id=%s AND role='assistant'
                        ORDER BY id DESC LIMIT 1
                        """,
                        (conv,),
                    ).fetchone()
                if row and row["status"] == "stopped":
                    stopped_row = row
                    break
                time.sleep(0.05)
            assert stopped_row is not None, "停止后部分回答未落库"
            assert stopped_row["content"].startswith("# 复习提纲")
            assert len(stopped_row["tool_trace"]) == 1
            assert stopped_row["tool_trace"][0]["name"] == "read_document"
            assert stopped_row["tool_trace"][0]["status"] == "done"
            time.sleep(0.8)
            assert _count_completed_extractions(conv) == 0
    finally:
        api_server.should_exit = True
        up_server.should_exit = True
        api_thread.join(timeout=5)
        up_thread.join(timeout=5)
