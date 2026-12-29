import asyncio
import json
import logging
import re
import threading
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, BackgroundTasks, HTTPException, Request
from fastapi.responses import StreamingResponse
from psycopg.types.json import Jsonb
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.agent.learning import LearningMode
from app.agent.loop import AgentEvent, CourseAgent
from app.clients.llm import (
    ChatConfigurationError,
    ChatProviderError,
    chat_completions_url,
    stream_chat_completion,
)
from app.core.access import get_owned_conversation, get_owned_course
from app.core.config import Settings, get_settings
from app.core.deps import CurrentUser
from app.core.security import SecretDecryptionError, decrypt_secret
from app.db.connection import connect
from app.memory import service as memory_service
from app.memory.extraction import extract_memories_for_conversation
from app.study import load_study, save_study

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["chat"])

CITATION_RE = re.compile(r"[\[【](\d{1,3})[\]】]")
INLINE_CODE_RE = re.compile(r"(?<!`)(`+)(?!`)(.+?)(?<!`)\1(?!`)")
REASONING_STORE_LIMIT = 16000
POLL_INTERVAL_SECONDS = 0.2
HEARTBEAT_INTERVAL_SECONDS = 10.0


class ConversationCreate(BaseModel):
    title: str | None = Field(default=None, max_length=80)


class MessageCreate(BaseModel):
    mode: LearningMode = "auto"
    content: str = Field(min_length=1, max_length=4000)


def _conversation_view(row: dict) -> dict:
    return {
        "id": row["id"],
        "course_id": row["course_id"],
        "title": row["title"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _message_view(row: dict) -> dict:
    citations = row.get("citations")
    tool_trace = row.get("tool_trace")
    return {
        "id": row["id"],
        "role": row["role"],
        "content": row["content"],
        "reasoning": row.get("reasoning") or "",
        "reasoning_ms": int(row.get("reasoning_ms") or 0),
        "status": row.get("status") or "completed",
        "citations": citations if isinstance(citations, list) else [],
        "tool_trace": tool_trace if isinstance(tool_trace, list) else [],
        "created_at": row["created_at"],
    }


@router.post("/courses/{course_id}/conversations", status_code=201)
def create_conversation(
    course_id: int,
    user: CurrentUser,
    body: ConversationCreate | None = None,
) -> dict:
    title = (body.title or "").strip() if body is not None else ""
    title = title[:80] or "新会话"
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        row = conn.execute(
            """
            INSERT INTO conversations (course_id, owner_id, title)
            VALUES (%s, %s, %s)
            RETURNING id, course_id, title, created_at, updated_at
            """,
            (course_id, user["id"], title),
        ).fetchone()
    return _conversation_view(row)


@router.get("/courses/{course_id}/conversations")
def list_conversations(course_id: int, user: CurrentUser) -> list[dict]:
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        rows = conn.execute(
            """
            SELECT id, course_id, title, created_at, updated_at
            FROM conversations
            WHERE course_id = %s AND owner_id = %s
            ORDER BY updated_at DESC, id DESC
            """,
            (course_id, user["id"]),
        ).fetchall()
    return [_conversation_view(row) for row in rows]


@router.get("/conversations/{conversation_id}")
def get_conversation(conversation_id: int, user: CurrentUser) -> dict:
    with connect() as conn:
        conversation = get_owned_conversation(conn, user["id"], conversation_id)
        rows = conn.execute(
            """
            SELECT id, role, content, reasoning, reasoning_ms, status, citations, tool_trace, created_at
            FROM messages WHERE conversation_id = %s ORDER BY id
            """,
            (conversation_id,),
        ).fetchall()
        by_message = {}
        for item in load_study(conn, conversation["course_id"], conversation_id):
            by_message.setdefault(item["message_id"], []).append(item)
    return {
        **_conversation_view(conversation),
        "messages": [{**_message_view(row), "items": by_message.get(row["id"], [])} for row in rows],
    }


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _context_view(index: int, context: dict) -> dict:
    return {
        "index": index,
        "chunk_id": context["chunk_id"],
        "document_id": context["document_id"],
        "document_title": context["document_title"],
        "locator": context["locator"],
        "page": context.get("page"),
        "slide": context.get("slide"),
        "document_version": context.get("document_version"),
        "snippet": context["content"],
        "kind": context.get("kind", "text"),
        "visual_id": context.get("visual_id"),
        "source_span": context.get("source_span"),
    }


def _prose_for_citations(answer: str) -> str:
    """Drop fenced blocks and inline code so [n] inside Mermaid/code is not a citation."""
    lines = answer.replace("\r\n", "\n").split("\n")
    kept: list[str] = []
    fence: str | None = None
    for line in lines:
        marker = re.match(r"^[ \t]*(`{3,}|~{3,})", line)
        if fence is not None:
            stripped = line.strip()
            if stripped and set(stripped) == {fence[0]} and len(stripped) >= len(fence):
                fence = None
            continue
        if marker:
            fence = marker.group(1)
            continue
        kept.append(line)
    return INLINE_CODE_RE.sub("", "\n".join(kept))


def _extract_citations(answer: str, contexts: list[dict]) -> list[dict]:
    indices: list[int] = []
    for match in CITATION_RE.finditer(_prose_for_citations(answer)):
        index = int(match.group(1))
        if 1 <= index <= len(contexts) and index not in indices:
            indices.append(index)
    return [_context_view(index, contexts[index - 1]) for index in indices]


def _build_memory_context(owner_id: int, course_title: str, content: str) -> str:
    """Load user memory without blocking chat: use lexical search if embedding fails."""
    query_vector: list[float] | None = None
    try:
        from app.clients.embedding import embed_query

        query_vector = embed_query(content)
    except Exception:
        logger.warning("memory query embedding failed for owner %s; using lexical fallback", owner_id)
    try:
        return memory_service.build_memory_context(
            owner_id, course_title, content, query_vector
        )
    except Exception:
        logger.exception("could not build memory context for conversation owner %s", owner_id)
        return ""


def _store_user_message(conversation_id: int, content: str) -> int:
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content)
            VALUES (%s, 'user', %s) RETURNING id
            """,
            (conversation_id, content),
        ).fetchone()
        title_fragment = " ".join(content.split())[:30] or "新会话"
        conn.execute(
            """
            UPDATE conversations
            SET title = CASE WHEN title = '新会话' THEN %s ELSE title END,
                updated_at = now()
            WHERE id = %s
            """,
            (title_fragment, conversation_id),
        )
    return int(row["id"])


def _store_assistant_message(
    conversation_id: int,
    answer: str,
    reasoning: str,
    citations: list[dict],
    status: str,
    reasoning_ms: int = 0,
    tool_trace: list[dict] | None = None,
) -> tuple[int, list[dict]]:
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO messages (conversation_id, role, content, reasoning, reasoning_ms, status, citations, tool_trace)
            VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s) RETURNING id
            """,
            (
                conversation_id,
                answer,
                reasoning,
                max(0, int(reasoning_ms)),
                status,
                Jsonb(citations),
                Jsonb(tool_trace or []),
            ),
        ).fetchone()
        items = save_study(conn, row["id"], answer, citations) if status == "completed" else []
        conn.execute(
            "UPDATE conversations SET updated_at = now() WHERE id = %s",
            (conversation_id,),
        )
    return int(row["id"]), items


def _append_reasoning(chunks: list[str], current_len: int, delta: str) -> tuple[int, str]:
    """Cap accumulated reasoning so runaway model loops cannot bloat DB/SSE."""
    remaining = REASONING_STORE_LIMIT - current_len
    if remaining <= 0 or not delta:
        return current_len, ""
    piece = delta[:remaining]
    chunks.append(piece)
    return current_len + len(piece), piece


async def _event_stream(
    *,
    request: Request,
    user_id: int,
    conversation_id: int,
    course_id: int,
    course_title: str,
    content: str,
    mode: str,
    history: list[dict],
    ready_rows: list[dict],
    model_config: dict,
    settings: Settings,
) -> AsyncIterator[str]:
    started_at = time.monotonic()
    answer_parts: list[str] = []
    reasoning_parts: list[str] = []
    reasoning_len = 0
    reasoning_ms = 0
    reasoning_started_at: float | None = None
    writing_started = False
    contexts: list[dict] = []
    user_saved = False
    completed = False
    stage = "retrieving"
    cancelled_event = threading.Event()
    tool_trace: dict[str, dict] = {}

    def elapsed_ms() -> int:
        return int((time.monotonic() - started_at) * 1000)

    def current_reasoning_ms() -> int:
        if reasoning_ms:
            return reasoning_ms
        if reasoning_started_at is not None:
            return int((time.monotonic() - reasoning_started_at) * 1000)
        return 0

    async def disconnected() -> bool:
        try:
            return await request.is_disconnected()
        except Exception:
            return False

    def snapshot_tool_trace() -> list[dict]:
        return [dict(entry) for entry in tool_trace.values()]

    def record_tool_event(data: dict, reasoning_chars: int) -> dict:
        cid = str(data.get("call_id") or f"anon-{len(tool_trace)}")
        existing = tool_trace.get(cid)
        if existing is not None and "reasoning_chars" in existing:
            offset = int(existing["reasoning_chars"])
        elif data.get("reasoning_chars") is not None:
            offset = max(0, int(data["reasoning_chars"]))
        else:
            offset = max(0, int(reasoning_chars))
        entry = {
            "call_id": cid,
            "round": int(data.get("round") or 0),
            "name": str(data.get("name") or ""),
            "label": str(data.get("label") or data.get("name") or ""),
            "status": str(data.get("status") or "done"),
            "detail": str(data.get("detail") or ""),
            "duration_ms": max(0, int(data.get("duration_ms") or 0)),
            "reasoning_chars": offset,
        }
        tool_trace[cid] = entry
        return entry

    def persist_message(status: str) -> dict | None:
        nonlocal completed
        answer = "".join(answer_parts)
        reasoning = "".join(reasoning_parts)
        citations = _extract_citations(answer, contexts)
        reasoning_ms_final = current_reasoning_ms()
        trace = snapshot_tool_trace()
        try:
            message_id, items = _store_assistant_message(
                conversation_id, answer, reasoning, citations, status, reasoning_ms_final, trace
            )
        except Exception:
            logger.exception(
                "could not store assistant message (%s) for conversation %s",
                status,
                conversation_id,
            )
            return None
        if status == "completed":
            completed = True
        return {
            "conversation_id": conversation_id,
            "message_id": message_id,
            "content": answer,
            "reasoning": reasoning,
            "citations": citations,
            "items": items,
            "status": status,
            "elapsed_ms": elapsed_ms(),
            "reasoning_ms": reasoning_ms_final,
            "tool_trace": trace,
        }

    def persist_stopped_if_partial() -> None:
        if completed or not user_saved:
            return
        answer = "".join(answer_parts)
        if not answer.strip():
            # No answer text arrived: do not leave a blank assistant bubble in history.
            return
        persist_message("stopped")

    agent_task: asyncio.Task | None = None
    try:
        # Yield immediately so the browser shows progress instead of waiting on retrieval.
        yield _sse("status", {"stage": stage})

        if not ready_rows:
            fallback_reply = "当前课程还没有已完成解析的文档，暂时无法回答。请先上传文档并等待解析完成。"
            try:
                user_message_id = await run_in_threadpool(_store_user_message, conversation_id, content)
                user_saved = True
            except Exception:
                logger.exception("could not store user message for conversation %s", conversation_id)
                yield _sse("error", {"message": "消息保存失败，请稍后重试"})
                return
            yield _sse("user", {"message_id": user_message_id})
            stage = "writing"
            yield _sse("status", {"stage": stage})
            answer_parts.append(fallback_reply)
            yield _sse("token", {"delta": fallback_reply})
            payload = persist_message("completed")
            if payload is None:
                yield _sse("error", {"message": "回答已生成，但保存失败"})
                return
            yield _sse("citations", {"citations": payload["citations"]})
            yield _sse("done", payload)
            return

        try:
            user_message_id = await run_in_threadpool(_store_user_message, conversation_id, content)
            user_saved = True
        except Exception:
            logger.exception("could not store user message for conversation %s", conversation_id)
            yield _sse("error", {"message": "消息保存失败，请稍后重试"})
            return
        yield _sse("user", {"message_id": user_message_id})

        memory_context = await run_in_threadpool(
            _build_memory_context, user_id, course_title, content
        )
        agent = CourseAgent.from_settings(settings)
        queue: asyncio.Queue[object] = asyncio.Queue()

        async def consume_agent() -> None:
            try:
                async for ev in agent.run(
                    model_config=model_config,
                    history=history,
                    content=content,
                    mode=mode,
                    ready_docs=ready_rows,
                    course_id=course_id,
                    course_title=course_title,
                    memory_context=memory_context,
                    settings=settings,
                    stream_fn=stream_chat_completion,
                    cancel_event=cancelled_event,
                    is_disconnected=disconnected,
                ):
                    queue.put_nowait(ev)
            except (ChatProviderError, ChatConfigurationError) as exc:
                queue.put_nowait(exc)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("unexpected agent failure for conversation %s", conversation_id)
                queue.put_nowait(ChatProviderError("对话处理失败，请稍后重试"))
            finally:
                queue.put_nowait(None)

        agent_task = asyncio.create_task(consume_agent())
        last_ping = time.monotonic()
        provider_error: str | None = None
        saw_complete = False
        last_sent_sources_len = 0

        async def stop_agent() -> None:
            cancelled_event.set()
            if agent_task is not None and not agent_task.done():
                agent_task.cancel()
            if agent_task is not None:
                await asyncio.gather(agent_task, return_exceptions=True)

        try:
            while True:
                try:
                    item = await asyncio.wait_for(queue.get(), timeout=POLL_INTERVAL_SECONDS)
                except asyncio.TimeoutError:
                    if cancelled_event.is_set() or await disconnected():
                        await stop_agent()
                        persist_stopped_if_partial()
                        return
                    if time.monotonic() - last_ping >= HEARTBEAT_INTERVAL_SECONDS:
                        last_ping = time.monotonic()
                        yield ": ping\n\n"
                    continue
                last_ping = time.monotonic()
                if item is None:
                    break
                if isinstance(item, Exception):
                    provider_error = str(item) or "对话模型调用失败"
                    break
                if cancelled_event.is_set() or await disconnected():
                    await stop_agent()
                    persist_stopped_if_partial()
                    return
                if not isinstance(item, AgentEvent):
                    continue

                if item.kind == "status":
                    next_stage = str(item.data.get("stage") or stage)
                    if next_stage != stage:
                        stage = next_stage
                        yield _sse("status", {"stage": stage})
                elif item.kind == "reasoning":
                    if reasoning_started_at is None:
                        reasoning_started_at = time.monotonic()
                    if not writing_started and stage != "thinking":
                        stage = "thinking"
                        yield _sse("status", {"stage": stage})
                    reasoning_len, emitted = _append_reasoning(
                        reasoning_parts, reasoning_len, str(item.data.get("delta") or "")
                    )
                    if emitted:
                        yield _sse("reasoning", {"delta": emitted})
                elif item.kind == "token":
                    piece = str(item.data.get("delta") or "")
                    if not piece:
                        continue
                    if not writing_started:
                        writing_started = True
                        if reasoning_started_at is not None and not reasoning_ms:
                            reasoning_ms = int((time.monotonic() - reasoning_started_at) * 1000)
                        if stage != "writing":
                            stage = "writing"
                            yield _sse("status", {"stage": stage})
                    answer_parts.append(piece)
                    yield _sse("token", {"delta": piece})
                elif item.kind == "tool":
                    entry = record_tool_event(dict(item.data), reasoning_len)
                    yield _sse("tool", entry)
                elif item.kind == "sources":
                    raw_contexts = item.data.get("contexts") or []
                    if isinstance(raw_contexts, list):
                        contexts = raw_contexts
                    if len(contexts) > last_sent_sources_len:
                        last_sent_sources_len = len(contexts)
                        sources = [_context_view(i, c) for i, c in enumerate(contexts, start=1)]
                        yield _sse("sources", {"citations": sources})
                elif item.kind == "complete":
                    saw_complete = True
                    if item.data.get("cancelled"):
                        cancelled_event.set()
                        persist_stopped_if_partial()
                        return
                    raw_contexts = item.data.get("contexts") or []
                    if isinstance(raw_contexts, list):
                        contexts = raw_contexts
                    for entry in item.data.get("tool_trace") or []:
                        record_tool_event(entry, reasoning_len)
        finally:
            if not agent_task.done():
                cancelled_event.set()
                agent_task.cancel()
                await asyncio.gather(agent_task, return_exceptions=True)

        if provider_error is not None:
            if "".join(answer_parts).strip():
                persist_message("failed")
            yield _sse("error", {"message": provider_error})
            return

        if not saw_complete:
            yield _sse("error", {"message": "对话模型没有返回正文内容，请稍后重试"})
            return

        answer = "".join(answer_parts)
        if not answer.strip():
            yield _sse("error", {"message": "对话模型没有返回正文内容，请稍后重试"})
            return

        payload = persist_message("completed")
        if payload is None:
            yield _sse("error", {"message": "回答已生成，但保存失败"})
            return
        sources = [_context_view(i, c) for i, c in enumerate(contexts, start=1)]
        if len(sources) > last_sent_sources_len:
            yield _sse("sources", {"citations": sources})
        yield _sse("citations", {"citations": payload["citations"]})
        yield _sse("done", payload)
    except (asyncio.CancelledError, GeneratorExit):
        # Starlette/uvicorn cancels the task group on client disconnect (abort / refresh).
        # Cancelling `agent_task` in the inner finally closes the upstream HTTP response.
        cancelled_event.set()
        persist_stopped_if_partial()
        raise
    except Exception:
        logger.exception("chat stream failed for conversation %s", conversation_id)
        cancelled_event.set()
        persist_stopped_if_partial()
        yield _sse("error", {"message": "对话处理失败，请稍后重试"})
    finally:
        cancelled_event.set()
        if agent_task is not None and not agent_task.done():
            agent_task.cancel()
            await asyncio.gather(agent_task, return_exceptions=True)


@router.post("/conversations/{conversation_id}/messages")
async def send_message(
    conversation_id: int,
    body: MessageCreate,
    user: CurrentUser,
    request: Request,
) -> StreamingResponse:
    content = body.content.strip()
    if not content:
        raise HTTPException(status_code=422, detail="消息不能为空")
    settings = get_settings()
    with connect() as conn:
        conversation = get_owned_conversation(conn, user["id"], conversation_id)
        model_row = conn.execute(
            "SELECT base_url, model, api_key_ciphertext FROM chat_model_settings WHERE user_id = %s",
            (user["id"],),
        ).fetchone()
        history_rows = conn.execute(
            """
            SELECT role, content FROM messages
            WHERE conversation_id = %s ORDER BY id DESC LIMIT %s
            """,
            (conversation_id, settings.chat_history_messages),
        ).fetchall()
        ready_rows = conn.execute(
            """
            SELECT id, filename, version, chunk_count FROM documents
            WHERE course_id = %s AND is_current AND status = 'ready' AND NOT deleting
            ORDER BY id
            """,
            (conversation["course_id"],),
        ).fetchall()
    if model_row is None:
        raise HTTPException(status_code=409, detail="请先配置对话模型")
    try:
        api_key = decrypt_secret(model_row["api_key_ciphertext"], settings)
    except SecretDecryptionError:
        raise HTTPException(
            status_code=409, detail="已保存的对话模型密钥无法解密，请重新配置"
        ) from None
    try:
        chat_completions_url(model_row["base_url"])
    except ChatConfigurationError as exc:
        raise HTTPException(status_code=409, detail=f"对话模型配置无效：{exc}") from None
    model_config = {
        "base_url": model_row["base_url"],
        "model": model_row["model"],
        "api_key": api_key,
    }
    history = list(reversed(history_rows))

    generator = _event_stream(
        request=request,
        user_id=user["id"],
        conversation_id=conversation_id,
        course_id=conversation["course_id"],
        course_title=conversation["course_title"],
        content=content,
        mode=body.mode,
        history=history,
        ready_rows=ready_rows,
        model_config=model_config,
        settings=settings,
    )
    background_tasks = BackgroundTasks()
    background_tasks.add_task(
        extract_memories_for_conversation, user["id"], conversation_id
    )
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
        background=background_tasks,
    )


class Attempt(BaseModel):
    choice: int | None = Field(default=None, ge=0, le=2, strict=True)
    remembered: bool | None = Field(default=None, strict=True)


@router.get("/courses/{course_id}/study")
def course_study(course_id: int, user: CurrentUser) -> list[dict]:
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        return load_study(conn, course_id)


@router.post("/courses/{course_id}/study/{item_id}")
def attempt(course_id: int, item_id: int, body: Attempt, user: CurrentUser) -> dict:
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        item = conn.execute(
            """SELECT i.correct FROM study_items i JOIN messages m ON i.message_id=m.id
               JOIN conversations cv ON cv.id=m.conversation_id
               JOIN chunks ch ON ch.id=i.chunk_id JOIN documents d ON d.id=ch.document_id
               WHERE i.id=%s AND cv.course_id=%s AND cv.owner_id=%s
                 AND d.course_id=cv.course_id AND NOT d.deleting FOR UPDATE OF i""",
            (item_id, course_id, user["id"]),
        ).fetchone()
        if not item:
            raise HTTPException(404, "练习不存在")
        quiz = item["correct"] is not None
        if quiz != (body.choice is not None) or quiz == (body.remembered is not None):
            raise HTTPException(422, "作答类型不匹配")
        mastered = item["correct"] == body.choice if quiz else body.remembered
        conn.execute("UPDATE study_items SET mastered=%s WHERE id=%s", (mastered, item_id))
        return {"mastered": mastered}
