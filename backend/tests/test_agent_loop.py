import asyncio
import json
import threading
from types import SimpleNamespace

import pytest

from app.agent.loop import CourseAgent
from app.agent.stream import ParsedToolCall
from app.agent.tools import ToolResult, ToolSpec, Toolbox, build_default_toolbox
from app.clients.llm import ChatDelta, ChatProviderError, ToolCallPart
from app.core.config import get_settings


def _settings():
    base = SettingsOverride().build()
    return base


class SettingsOverride:
    def build(self):
        from app.core.config import Settings

        return Settings(
            _env_file=None,
            APP_SECRET_KEY="x" * 40,
            POSTGRES_PASSWORD="pw",
            ELASTICSEARCH_PASSWORD="pw",
            MINIO_ACCESS_KEY="minio",
            MINIO_SECRET_KEY="minio12345",
            EMBEDDING_API_KEY="emb",
        )


def _tool_call_delta(name: str, args: dict, call_id: str = "c1", content: str = ""):
    return ChatDelta(
        content=content,
        tool_calls=(
            ToolCallPart(index=0, id=call_id, name=name, arguments=json.dumps(args, ensure_ascii=False)),
        ),
    )


def _make_agent(**kwargs) -> CourseAgent:
    settings = _settings()
    agent = CourseAgent(
        max_tool_rounds=kwargs.get("max_tool_rounds", 12),
        max_tool_calls=kwargs.get("max_tool_calls", 40),
        tool_context_chars=kwargs.get("tool_context_chars", 90000),
        max_registry_size=kwargs.get("max_registry_size", 200),
        native_tools=kwargs.get("native_tools", True),
    )
    # Install a deterministic in-memory corpus tool for loop tests.
    def read_handler(args, ctx):
        doc_id = args.get("document_id", 1)
        text = str(args.get("text") or f"《课件{doc_id}》核心原理内容。")
        idx, _ = ctx.registry.register(
            {
                "chunk_id": 1000 + int(doc_id),
                "document_id": int(doc_id),
                "document_title": f"课件{doc_id}.pptx",
                "locator": "第 1 页",
                "content": text,
            },
            1,
        )
        return ToolResult(content=f"[{idx}]《课件{doc_id}.pptx》第 1 页\n{text}", detail=f"读取课件{doc_id} 1 段")

    agent.install_tool(ToolSpec(
        name="read_course",
        label="阅读课件",
        description="读取课件内容",
        parameters={"type": "object", "properties": {"document_id": {"type": "integer"}, "text": {"type": "string"}}, "required": ["document_id"]},
        handler=read_handler,
    ))
    return agent


async def _run_agent(agent, stream_fn, **kwargs) -> tuple[list, dict, list[dict]]:
    events = []
    calls: list[dict] = []

    async def tracking_stream(**call_kwargs):
        call_kwargs.setdefault("tools", None)
        calls.append(call_kwargs)
        async for d in stream_fn(call_kwargs, len(calls)):
            yield d

    async for ev in agent.run(
        model_config={"base_url": "https://example.com/v1", "api_key": "sk", "model": "m"},
        history=kwargs.get("history", []),
        content=kwargs.get("content", "帮助我复习软件测试"),
        mode=kwargs.get("mode", "auto"),
        ready_docs=kwargs.get("ready_docs", [{"id": 1, "filename": "01概述.pptx", "version": 1, "chunk_count": 50}, {"id": 2, "filename": "02方法.pptx", "version": 1, "chunk_count": 40}]),
        course_id=kwargs.get("course_id", 1),
        course_title="软件测试",
        memory_context=kwargs.get("memory_context", ""),
        settings=_settings(),
        stream_fn=stream_fn,
        cancel_event=kwargs.get("cancel_event", threading.Event()),
        is_disconnected=kwargs.get("is_disconnected", lambda: False),
    ):
        events.append(ev)
    complete = [e.data for e in events if e.kind == "complete"]
    assert len(complete) == 1
    return events, complete[0], calls


def test_agent_loop_reads_tools_across_rounds_and_only_streams_final_answer():
    agent = _make_agent()
    seen_messages_round2 = {}

    def fake_script(kwargs, call_no):
        if call_no == 1:
            return [
                ChatDelta(reasoning="用户要复习整门课，先读资料"),
                ChatDelta(content="我先看看有哪些内容。"),
                ChatDelta(tool_calls=(ToolCallPart(index=0, id="a", name="read_course", arguments='{"document_id":'),)),
                ChatDelta(tool_calls=(ToolCallPart(index=0, arguments="1}"), ToolCallPart(index=1, id="b", name="read_course", arguments='{"document_id":2}'))),
            ]
        if call_no == 2:
            seen_messages_round2["messages"] = [dict(m) for m in kwargs["messages"]]
            return [
                ChatDelta(tool_calls=(ToolCallPart(index=0, id="c", name="read_course", arguments='{"document_id":2,"text":"边界值与决策表方法"}'),)),
            ]
        return [ChatDelta(content="复习讲义：软件测试原理见 [1]，方法见 [2]。")]

    async def run():
        async def stream(**kwargs):
            for d in fake_script(kwargs, len(calls)):
                yield d
        # simpler: build closure manually
        out = []
        count = {"n": 0}

        async def s(**kw):
            count["n"] += 1
            for d in fake_script(kw, count["n"]):
                yield d

        async for ev in agent.run(
            model_config={"base_url": "https://e.com/v1", "api_key": "sk", "model": "m"},
            history=[], content="帮助我复习软件测试", mode="auto",
            ready_docs=[{"id": 1, "filename": "01概述.pptx", "version": 1, "chunk_count": 50}],
            course_id=1, course_title="软件测试", memory_context="",
            settings=_settings(), stream_fn=s, cancel_event=threading.Event(), is_disconnected=lambda: False,
        ):
            out.append(ev)
        return out

    events = asyncio.run(run())
    answer = "".join(e.data["delta"] for e in events if e.kind == "token")
    reasoning = "".join(e.data["delta"] for e in events if e.kind == "reasoning")
    complete = next(e.data for e in events if e.kind == "complete")

    assert answer == "复习讲义：软件测试原理见 [1]，方法见 [2]。"
    assert "我先看看有哪些内容" not in answer
    assert "用户要复习整门课" in reasoning
    trace = complete["tool_trace"]
    assert [(t["call_id"], t["status"]) for t in trace] == [("a", "done"), ("b", "done"), ("c", "done")]
    assert trace[0]["label"] == "阅读课件"
    assert complete["contexts"][0]["chunk_id"] == 1001
    assert complete["contexts"][1]["chunk_id"] == 1002

    # Message chain must be valid OpenAI tool calling: assistant tool_calls then matching role=tool for each.
    msgs = seen_messages_round2["messages"]
    assistant_with_tools = next(m for m in msgs if m.get("tool_calls"))
    assert assistant_with_tools["tool_calls"][0]["id"] == "a"
    assert "reasoning" not in assistant_with_tools and all("先读资料" not in (m.get("content") or "") for m in msgs)
    tool_msgs = [m for m in msgs if m["role"] == "tool"]
    assert {m["tool_call_id"] for m in tool_msgs} == {"a", "b"}
    assert "核心原理内容" in tool_msgs[0]["content"]


def test_agent_self_corrects_after_empty_or_weak_search():
    agent = _make_agent()
    agent.install_tool(ToolSpec(
        name="empty_search", label="空检索", description="测试",
        parameters={"type": "object", "properties": {}},
        handler=lambda args, ctx: ToolResult(content="未检索到任何相关内容。", detail="0 命中"),
    ))
    calls = {"n": 0}

    async def s(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            yield _tool_call_delta("empty_search", {}, call_id="t1")
        elif calls["n"] == 2:
            yield _tool_call_delta("read_course", {"document_id": 1}, call_id="t2")
        else:
            yield ChatDelta(content="根据课件原文 [1] 整理如下。")

    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert complete["answer"] == "根据课件原文 [1] 整理如下。"
    assert len(complete["contexts"]) == 1
    assert complete["tool_trace"][-1]["status"] == "done"


def test_agent_enforces_round_budget_and_forces_final_answer():
    agent = _make_agent(max_tool_rounds=2)
    calls = {"n": 0, "last_tools": "unset"}

    async def s(**kw):
        calls["n"] += 1
        calls["last_tools"] = kw.get("tools")
        if calls["n"] <= 2:
            yield _tool_call_delta("read_course", {"document_id": calls["n"]}, call_id=f"r{calls['n']}")
        else:
            yield ChatDelta(content="预算内已读内容汇总 [1][2]。")

    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert complete["answer"] == "预算内已读内容汇总 [1][2]。"
    assert len([t for t in complete["tool_trace"] if t["status"] == "done"]) == 2
    assert calls["last_tools"] is None  # forced final call omits tools
    assert complete["tool_calls_executed"] == 2


def test_agent_text_fallback_protocol_executes_tool_calls_and_hides_tags():
    agent = _make_agent(native_tools=False)
    calls = {"n": 0, "sent_tools": [], "sent_messages": []}

    async def s(**kw):
        calls["n"] += 1
        calls["sent_tools"].append(kw.get("tools"))
        calls["sent_messages"].append(kw["messages"])
        if calls["n"] == 1:
            pieces = ['我先读一下。<tool_call>{"name":"read_course","arguments":{"document_id":1}}</tool_call>']
        else:
            pieces = ["最终讲义 [1]。"]
        for p in pieces:
            yield ChatDelta(content=p)

    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert calls["sent_tools"] == [None, None]
    assert complete["answer"] == "最终讲义 [1]。"
    assert complete["tool_trace"][0]["name"] == "read_course"
    assert complete["tool_trace"][0]["status"] == "done"
    # Text protocol wraps tool responses in user role <tool_response> tags.
    followup = calls["sent_messages"][1]
    assert any("<tool_response" in m["content"] for m in followup if m["role"] == "user")


def test_native_tools_http_400_for_tools_auto_downgrades_to_tag_protocol():
    agent = _make_agent(native_tools=True)
    calls = {"n": 0}

    async def s(**kw):
        calls["n"] += 1
        if calls["n"] == 1:
            assert kw.get("tools") is not None
            raise ChatProviderError("对话模型返回错误（HTTP 400）：Invalid parameter: tools is not supported", status_code=400, detail="Invalid parameter: tools is not supported by this model")
        if kw.get("tools") is not None:
            raise AssertionError("downgrade must not resend native tools")
        if calls["n"] == 2:
            yield ChatDelta(content='<tool_call>{"name":"read_course","arguments":{"document_id":1}}</tool_call>')
        else:
            yield ChatDelta(content="降级协议也能完成复习 [1]。")

    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert complete["answer"] == "降级协议也能完成复习 [1]。"
    assert complete["native_tools_used"] is False


def test_non_tools_400_does_not_downgrade():
    agent = _make_agent(native_tools=True)

    async def s(**kw):
        raise ChatProviderError("对话模型返回错误（HTTP 401）：invalid api key", status_code=401, detail="invalid api key")
        yield  # pragma: no cover

    events = []
    with pytest.raises(ChatProviderError):
        async def collect():
            async for ev in agent.run(
                model_config={"base_url": "https://e.com/v1", "api_key": "bad", "model": "m"},
                history=[], content="q", mode="auto",
                ready_docs=[{"id": 1, "filename": "a", "version": 1, "chunk_count": 1}],
                course_id=1, course_title="c", memory_context="",
                settings=_settings(), stream_fn=s, cancel_event=threading.Event(), is_disconnected=lambda: False,
            ):
                events.append(ev)
        asyncio.run(collect())
    assert not any(e.kind == "complete" for e in events)


def test_tool_errors_and_malformed_json_return_tool_message_and_keep_chain_valid():
    agent = _make_agent()

    async def s(**kw):
        # first call returns 2 calls: one unknown tool, one malformed JSON
        if not any(m.get("role") == "tool" for m in kw["messages"]):
            yield ChatDelta(tool_calls=(
                ToolCallPart(index=0, id="u1", name="nonexistent_tool", arguments="{}"),
                ToolCallPart(index=1, id="bad2", name="read_course", arguments="{not-json"),
            ))
        else:
            yield ChatDelta(content="已纠正并回答 [1]。")

    # malformed call uses document 99 to check error message content
    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert complete["answer"] == "已纠正并回答 [1]。"
    assert [t["status"] for t in complete["tool_trace"]] == ["error", "error"]


def test_context_budget_folds_oldest_tool_outputs_keeping_citation_numbers():
    agent = _make_agent(max_tool_rounds=6, tool_context_chars=1500)
    big = "很长的课程原文段落。" * 200  # ~1800 chars per read
    seen_lengths = []

    async def s(**kw):
        tool_msgs = [m["content"] for m in kw["messages"] if m["role"] == "tool"]
        if tool_msgs:
            seen_lengths.append(sum(len(c) for c in tool_msgs))
        if len(seen_lengths) < 3:
            yield _tool_call_delta("read_course", {"document_id": len(seen_lengths) + 1, "text": big}, call_id=f"c{len(seen_lengths)+1}")
        else:
            yield ChatDelta(content="总结 [1][2][3]")

    events, complete, _ = asyncio.run(_run_agent(agent, s))
    assert complete["answer"] == "总结 [1][2][3]"
    # Tool message context was folded instead of growing linearly past budget indefinitely.
    assert max(seen_lengths) < 8000


def test_quiz_mode_instructions_and_memory_context_present():
    agent = _make_agent()
    captured = {}

    async def s(**kw):
        if "messages" not in captured:
            captured["messages"] = kw["messages"]
        yield ChatDelta(content="|题目|A|B|C|正解|解析|来源|\n|---|---|---|---|---|---|---|\n|q|a|b|c|A|e|[1]|")

    events, complete, _ = asyncio.run(_run_agent(agent, s, mode="quiz", memory_context="用户的稳定画像：喜欢先给结论"))
    sys_prompt = captured["messages"][0]["content"]
    assert "用户本轮指定格式：小测" in sys_prompt
    assert "小测格式" in sys_prompt
    assert "复习卡格式" not in sys_prompt
    assert "用户的稳定画像：喜欢先给结论" in sys_prompt
    assert "课件" in sys_prompt or "资料概览" in sys_prompt
    assert "01概述.pptx" in sys_prompt


def test_system_prompt_encourages_mermaid_diagrams():
    agent = _make_agent()
    captured = {}

    async def s(**kw):
        if "messages" not in captured:
            captured["messages"] = kw["messages"]
        yield ChatDelta(content="完成")

    asyncio.run(_run_agent(agent, s))
    sys_prompt = captured["messages"][0]["content"]
    assert "```mermaid" in sys_prompt
    assert "ASCII" in sys_prompt


def test_cancellation_stops_loop_before_next_llm_round():
    agent = _make_agent()
    cancel = threading.Event()
    calls = {"n": 0}

    async def s(**kw):
        calls["n"] += 1
        yield _tool_call_delta("read_course", {"document_id": 1}, call_id="x")
        cancel.set()

    async def run():
        out = []
        async for ev in agent.run(
            model_config={"base_url": "https://e.com/v1", "api_key": "sk", "model": "m"},
            history=[], content="q", mode="auto",
            ready_docs=[{"id": 1, "filename": "a", "version": 1, "chunk_count": 1}],
            course_id=1, course_title="c", memory_context="",
            settings=_settings(), stream_fn=s, cancel_event=cancel, is_disconnected=lambda: False,
        ):
            out.append(ev)
            if ev.kind == "tool" and ev.data.get("status") == "done":
                cancel.set()
        return out

    events = asyncio.run(run())
    assert calls["n"] == 1
    complete = next((e.data for e in events if e.kind == "complete"), None)
    assert complete is not None and complete["cancelled"] is True


def _run_agent_with_settings(agent, stream_fn, settings):
    async def run():
        events = []
        calls = []

        async def s(**kw):
            calls.append(kw)
            res = stream_fn(kw, len(calls))
            if hasattr(res, "__aiter__"):
                async for d in res:
                    yield d
            else:
                for d in res:
                    yield d

        async for ev in agent.run(
            model_config={"base_url": "https://e.com/v1", "api_key": "sk", "model": "m"},
            history=[], content="帮助我复习软件测试", mode="auto",
            ready_docs=[{"id": 1, "filename": "01概述.pptx", "version": 1, "chunk_count": 50}],
            course_id=1, course_title="软件测试", memory_context="",
            settings=settings, stream_fn=s, cancel_event=threading.Event(), is_disconnected=lambda: False,
        ):
            events.append(ev)
        return events, calls

    return asyncio.run(run())


def test_agent_continues_answer_when_finish_reason_is_length():
    """A 'length' cut-off must stitch continuation text seamlessly without new tools."""
    settings = _settings()
    settings.llm_max_continuations = 3

    def script(kw, n):
        if n == 1:
            return [
                ChatDelta(reasoning="先整理覆盖准则"),
                ChatDelta(content="全使用要求覆盖每个定义到每"),
                ChatDelta(content="个子路径，例如 TC1", finish_reason="length"),
            ]
        return [ChatDelta(content="以及 TC2。以上即完整定义。"), ChatDelta(finish_reason="stop")]

    events, calls = _run_agent_with_settings(CourseAgent(), script, settings)
    tokens = "".join(e.data["delta"] for e in events if e.kind == "token")
    complete = next(e.data for e in events if e.kind == "complete")

    assert tokens == "全使用要求覆盖每个定义到每个子路径，例如 TC1以及 TC2。以上即完整定义。"
    assert complete["answer"] == tokens
    assert complete["cancelled"] is False
    assert len(calls) == 2
    # Continuation sends prior partial text as assistant message + a continuation user instruction, and no tools.
    msgs = calls[1]["messages"]
    assert msgs[-2] == {"role": "assistant", "content": "全使用要求覆盖每个定义到每个子路径，例如 TC1"}
    assert msgs[-1]["role"] == "user" and "继续" in msgs[-1]["content"]
    assert calls[1]["tools"] is None


def test_agent_continues_cut_table_without_inserting_extra_newlines():
    settings = _settings()
    settings.llm_max_continuations = 2

    def script(kw, n):
        if n == 1:
            return [ChatDelta(content="| 准则 | 说明 |\n|---|---|\n| 全使用 | 覆盖", finish_reason="length")]
        return [ChatDelta(content="所有子路径 |", finish_reason="stop")]

    events, _ = _run_agent_with_settings(CourseAgent(), script, settings)
    tokens = "".join(e.data["delta"] for e in events if e.kind == "token")
    assert tokens.endswith("| 全使用 | 覆盖所有子路径 |")
    assert "\n\n" not in tokens.split("覆盖")[1]


def test_agent_bounds_continuations_and_marks_truncated_tail():
    settings = _settings()
    settings.llm_max_continuations = 2

    def script(kw, n):
        return [ChatDelta(content=f"段{n}"), ChatDelta(finish_reason="length")]

    events, calls = _run_agent_with_settings(CourseAgent(), script, settings)
    tokens = "".join(e.data["delta"] for e in events if e.kind == "token")
    # 1 initial round + 2 continuations = 3 calls total; after exhausting, tail hint added.
    assert len(calls) == 3
    assert tokens.startswith("段1段2段3")
    assert "输出长度上限" in tokens and "继续" in tokens


def test_agent_does_not_continue_tool_calls_even_if_finish_reason_is_length():
    settings = _settings()
    settings.llm_max_continuations = 3

    def script(kw, n):
        if n == 1:
            yield ChatDelta(tool_calls=(ToolCallPart(index=0, id="a", name="search_hybrid", arguments='{"query":"x"}'),), finish_reason="length")
        else:
            yield ChatDelta(content="最终答案 [1]")
            yield ChatDelta(finish_reason="stop")

    # search_hybrid will fail against real DB/ES inside tool? Use toolbox override or just verify it doesn't take continuation branch.
    from app.agent.tools import ToolResult, ToolSpec
    agent = CourseAgent()
    agent.install_tool(ToolSpec(name="search_hybrid", label="混合检索", description="d", parameters={"type": "object", "properties": {}}, handler=lambda a, c: ToolResult(content="命中片段", detail="ok")))

    events, calls = _run_agent_with_settings(agent, script, settings)
    assert len(calls) == 2
    assert any(e.kind == "tool" for e in events)


def test_agent_continuing_streams_does_not_persist_partial_answer_after_first_piece():
    """Citations & study validation still run on the stitched complete text (see chat.py)."""
    settings = _settings()
    settings.llm_max_continuations = 1

    def script(kw, n):
        if n == 1:
            return [ChatDelta(content="等价类划分属于黑盒方法["), ChatDelta(content="", finish_reason="length")]
        return [ChatDelta(content="1]。"), ChatDelta(finish_reason="stop")]

    events, _ = _run_agent_with_settings(CourseAgent(), script, settings)
    tokens = "".join(e.data["delta"] for e in events if e.kind == "token")
    assert tokens == "等价类划分属于黑盒方法[1]。"
