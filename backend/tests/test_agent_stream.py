import json

from app.agent.stream import StreamRoundParser, ToolTagFilter
from app.clients.llm import ChatDelta, ToolCallPart


def _events(parser: StreamRoundParser, deltas: list[ChatDelta]):
    events = []
    for d in deltas:
        events.extend(parser.feed(d))
    events.extend(parser.finish())
    return events, parser.tool_calls()


def test_tool_call_accumulator_merges_parallel_indices_and_fragmented_arguments():
    parser = StreamRoundParser(native_tools=True)
    deltas = [
        ChatDelta(reasoning="分析中"),
        ChatDelta(tool_calls=(
            ToolCallPart(index=0, id="call_a", name="read_doc", arguments='{"docu'),
            ToolCallPart(index=1, id="call_b", name="search_hybrid", arguments='{"query": "边界'),
        )),
        ChatDelta(tool_calls=(
            ToolCallPart(index=1, arguments='值"}'),
            ToolCallPart(index=0, arguments='ment_id": 3}'),
        )),
    ]
    events, calls = _events(parser, deltas)
    assert [c.name for c in calls] == ["read_doc", "search_hybrid"]
    assert calls[0].id == "call_a" and calls[0].arguments == {"document_id": 3}
    assert calls[1].id == "call_b" and calls[1].arguments == {"query": "边界值"}
    assert all(c.error is None for c in calls)
    assert ("reasoning", "分析中") in events


def test_tool_call_accumulator_reports_invalid_json_as_error_for_model_retry():
    parser = StreamRoundParser(native_tools=True)
    _, calls = _events(parser, [
        ChatDelta(tool_calls=(ToolCallPart(index=0, id="c1", name="read_document", arguments="{bad"),)),
    ])
    assert len(calls) == 1
    assert calls[0].error is not None
    assert calls[0].arguments is None


def test_missing_tool_call_id_gets_generated_id():
    parser = StreamRoundParser(native_tools=True)
    _, calls = _events(parser, [
        ChatDelta(tool_calls=(ToolCallPart(index=0, name="list_documents", arguments="{}"),)),
    ])
    assert calls[0].id and calls[0].arguments == {}


def test_lookahead_buffer_holds_tool_preamble_out_of_answer_tokens():
    parser = StreamRoundParser(native_tools=True)
    events, calls = _events(parser, [
        ChatDelta(content="我先查看一下"),
        ChatDelta(content="课程里有哪些资料。"),
        ChatDelta(tool_calls=(ToolCallPart(index=0, id="c1", name="list_documents", arguments="{}"),)),
        ChatDelta(content="不应进入正文"),
    ])
    tokens = "".join(text for kind, text in events if kind == "token")
    notices = "".join(text for kind, text in events if kind == "notice")
    assert tokens == ""
    assert calls[0].name == "list_documents"
    assert "我先查看一下课程里有哪些资料。" in notices


def test_lookahead_buffer_streams_final_answer_progressively():
    parser = StreamRoundParser(native_tools=True)
    body = "一、软件测试基础\n" + "边界值测试关注输入域的边界。" * 10
    pieces = [body[i:i + 7] for i in range(0, len(body), 7)]
    events, calls = _events(parser, [ChatDelta(content=p) for p in pieces])
    tokens = [text for kind, text in events if kind == "token"]
    assert len(tokens) >= 2  # progressive, not buffered until the end
    assert "".join(tokens) == body
    assert calls == []


def test_lookahead_buffer_flushes_short_answer_at_stream_end():
    parser = StreamRoundParser(native_tools=True)
    events, calls = _events(parser, [ChatDelta(content="简短回答 [1]。")])
    assert "".join(text for kind, text in events if kind == "token") == "简短回答 [1]。"
    assert calls == []


def test_tool_tag_filter_handles_split_tags_and_preserves_ordinary_angle_brackets():
    filt = ToolTagFilter()
    pieces = [
        "我先查资料。<tool",
        'box>保留</toolbox><tool',
        '_call>{"name":"search_hybrid","arguments":{"query":"决策',
        '表"}}</tool_',
        'call>\n<tool_call>{"name":"list_documents","arguments":{}}</tool_call>',
    ]
    text = ""
    raws: list[str] = []
    for piece in pieces:
        out = filt.feed(piece)
        text += out.content
        raws.extend(out.calls)
    tail = filt.flush()
    text += tail.content
    raws.extend(tail.calls)
    assert "<tool_call" not in text and "</tool_" not in text
    assert "<toolbox>保留</toolbox>" in text
    assert len(raws) == 2
    assert json.loads(raws[0])["name"] == "search_hybrid"
    assert json.loads(raws[1]) == {"name": "list_documents", "arguments": {}}


def test_text_protocol_parser_strips_tool_calls_and_keeps_only_final_body():
    parser = StreamRoundParser(native_tools=False)
    raw = '我先读一下。<tool_call>{"name":"read_document","arguments":{"document_id": 5}}</tool_call>'
    events, calls = _events(parser, [ChatDelta(content=raw[i:i + 4]) for i in range(0, len(raw), 4)])
    assert "".join(text for kind, text in events if kind == "token") == ""
    assert len(calls) == 1
    assert calls[0].name == "read_document"
    assert calls[0].arguments == {"document_id": 5}
