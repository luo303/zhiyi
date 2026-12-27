"""Stream helpers for the course agent tool loop.

Two concerns live here, separate from the HTTP client:
- `StreamRoundParser` accumulates streamed native `tool_calls` and filters optional
  `<tool_call>` tags when a provider does not accept the `tools` request field.
- A lookahead buffer keeps tool-round preambles ("我先查一下...") out of the answer
  body, so citations and study-table parsing only ever see the final answer.
"""

import json
from dataclasses import dataclass, field
from uuid import uuid4

from app.clients.llm import ChatDelta

LOOKAHEAD_MAX_CHARS = 40


@dataclass(frozen=True)
class ParsedToolCall:
    id: str
    name: str
    arguments: dict | None
    raw_arguments: str = ""
    error: str | None = None


@dataclass(frozen=True)
class TagFilterOutput:
    content: str = ""
    calls: tuple[str, ...] = ()


class ToolTagFilter:
    """Strip `<tool_call>...</tool_call>` segments, tolerating arbitrary chunk splits."""

    _OPEN = "<tool_call>"
    _CLOSE = "</tool_call>"

    def __init__(self) -> None:
        self._inside = False
        self._buf = ""

    def _partial_open_suffix_len(self) -> int:
        max_len = min(len(self._buf), len(self._OPEN) - 1)
        for size in range(max_len, 0, -1):
            if self._OPEN.startswith(self._buf[-size:]):
                return size
        return 0

    def feed(self, text: str) -> TagFilterOutput:
        if text:
            self._buf += text
        content_parts: list[str] = []
        calls: list[str] = []
        while self._buf:
            if not self._inside:
                idx = self._buf.find(self._OPEN)
                if idx != -1:
                    content_parts.append(self._buf[:idx])
                    self._buf = self._buf[idx + len(self._OPEN):]
                    self._inside = True
                    continue
                keep = self._partial_open_suffix_len()
                emit_len = len(self._buf) - keep
                if emit_len:
                    content_parts.append(self._buf[:emit_len])
                    self._buf = self._buf[emit_len:]
                break
            idx = self._buf.find(self._CLOSE)
            if idx == -1:
                # Inside a tool call: keep buffering until the closing tag arrives.
                break
            raw = self._buf[:idx].strip()
            if raw:
                calls.append(raw)
            self._buf = self._buf[idx + len(self._CLOSE):]
            self._inside = False
        return TagFilterOutput(content="".join(content_parts), calls=tuple(calls))

    def flush(self) -> TagFilterOutput:
        content = "" if self._inside else self._buf
        calls: list[str] = []
        if self._inside:
            raw = self._buf.strip()
            if raw:
                try:
                    json.loads(raw)
                    calls.append(raw)
                except ValueError:
                    pass
        self._buf = ""
        self._inside = False
        return TagFilterOutput(content=content, calls=tuple(calls))


@dataclass
class _CallBucket:
    id: str = ""
    name: str = ""
    argument_parts: list[str] = field(default_factory=list)


class StreamRoundParser:
    """Convert one LLM stream into display events and finalized tool calls.

    feed() yields tuples:
      ("reasoning", text) -- model reasoning to display
      ("token", text)     -- verified answer-body text
      ("notice", text)    -- tool-round preamble text shown in the thinking panel only
    """

    def __init__(self, *, native_tools: bool, lookahead: bool = True) -> None:
        self.native_tools = native_tools
        self._buckets: dict[int, _CallBucket] = {}
        self._tag_filter = None if native_tools else ToolTagFilter()
        self._lookahead: list[str] = []
        self._lookahead_len = 0
        # Continuation rounds are already inside the verified answer body, so
        # they stream tokens immediately without the preamble lookahead buffer.
        self._released = not lookahead
        self._saw_tool_signal = False
        self._extra_calls: list[ParsedToolCall] = []
        self._finalized_calls: list[ParsedToolCall] | None = None

    def _handle_content(self, text: str, events: list[tuple[str, str]]) -> None:
        if not text:
            return
        if self._saw_tool_signal:
            events.append(("notice", text))
            return
        if self._released:
            events.append(("token", text))
            return
        self._lookahead.append(text)
        self._lookahead_len += len(text)
        if self._lookahead_len >= LOOKAHEAD_MAX_CHARS:
            self._released = True
            joined = "".join(self._lookahead)
            self._lookahead = []
            events.append(("token", joined))

    def feed(self, delta: ChatDelta) -> list[tuple[str, str]]:
        events: list[tuple[str, str]] = []
        if delta.reasoning:
            events.append(("reasoning", delta.reasoning))
        if self.native_tools:
            if delta.tool_calls:
                self._saw_tool_signal = True
            for part in delta.tool_calls:
                bucket = self._buckets.setdefault(part.index, _CallBucket())
                if part.id:
                    bucket.id += part.id
                if part.name:
                    bucket.name += part.name
                if part.arguments:
                    bucket.argument_parts.append(part.arguments)
            self._handle_content(delta.content, events)
        else:
            assert self._tag_filter is not None
            out = self._tag_filter.feed(delta.content)
            for raw in out.calls:
                self._extra_calls.append(_parse_tag_call(raw))
            if self._extra_calls:
                self._saw_tool_signal = True
            self._handle_content(out.content, events)
        return events

    def finish(self) -> list[tuple[str, str]]:
        if self._finalized_calls is not None:
            return []
        events: list[tuple[str, str]] = []
        if self._tag_filter is not None:
            tail = self._tag_filter.flush()
            for raw in tail.calls:
                self._extra_calls.append(_parse_tag_call(raw))
            if self._extra_calls:
                self._saw_tool_signal = True
            self._handle_content(tail.content, events)

        if self.native_tools:
            calls: list[ParsedToolCall] = []
            for index in sorted(self._buckets):
                bucket = self._buckets[index]
                raw = "".join(bucket.argument_parts)
                calls.append(_parse_native_call(bucket.id, bucket.name, raw))
        else:
            calls = list(self._extra_calls)

        self._finalized_calls = calls
        if calls:
            self._saw_tool_signal = True
        if self._lookahead:
            buffered = "".join(self._lookahead)
            self._lookahead = []
            if not calls:
                events.append(("token", buffered))
            else:
                events.append(("notice", buffered))
        return events

    def tool_calls(self) -> list[ParsedToolCall]:
        if self._finalized_calls is None:
            self.finish()
        assert self._finalized_calls is not None
        return list(self._finalized_calls)


def _loads_arguments(raw: str) -> tuple[dict | None, str | None]:
    text = raw.strip()
    if not text:
        return {}, None
    try:
        value = json.loads(text)
        if isinstance(value, str):
            value = json.loads(value)
    except ValueError:
        return None, f"工具参数不是合法 JSON：{text[:200]}"
    if not isinstance(value, dict):
        return None, '工具参数必须是 JSON 对象（例如 {"query": "..."}）'
    return value, None


def _parse_native_call(call_id: str, name: str, raw: str) -> ParsedToolCall:
    resolved_id = call_id.strip() or f"call_{uuid4().hex[:16]}"
    clean_name = name.strip()
    if not clean_name:
        return ParsedToolCall(
            id=resolved_id, name="", arguments=None, raw_arguments=raw, error="工具调用缺少 name 字段"
        )
    arguments, error = _loads_arguments(raw)
    return ParsedToolCall(
        id=resolved_id, name=clean_name, arguments=arguments, raw_arguments=raw, error=error
    )


def _parse_tag_call(raw: str) -> ParsedToolCall:
    try:
        value = json.loads(raw)
    except ValueError:
        return ParsedToolCall(
            id=f"call_{uuid4().hex[:16]}",
            name="",
            arguments=None,
            raw_arguments=raw,
            error=f"<tool_call> 内容不是合法 JSON：{raw[:200]}",
        )
    if not isinstance(value, dict):
        return ParsedToolCall(
            id=f"call_{uuid4().hex[:16]}",
            name="",
            arguments=None,
            raw_arguments=raw,
            error="<tool_call> 内容必须是 JSON 对象",
        )
    name = str(value.get("name") or "").strip()
    args_value = value.get("arguments", {})
    raw_args = json.dumps(args_value, ensure_ascii=False)
    if isinstance(args_value, str):
        arguments, error = _loads_arguments(args_value)
    elif isinstance(args_value, dict):
        arguments, error = args_value, None
    else:
        arguments, error = None, "arguments 必须是 JSON 对象"
    call_id = str(value.get("id") or "").strip() or f"call_{uuid4().hex[:16]}"
    if not name:
        error = "工具调用缺少 name 字段"
    return ParsedToolCall(
        id=call_id, name=name, arguments=arguments, raw_arguments=raw_args, error=error
    )
