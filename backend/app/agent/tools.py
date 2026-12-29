"""Course tools for the agent loop.

Every tool runs inside `ToolContext` which is bound to one conversation's `course_id`
and its current ready document versions (`versions: {document_id: version}`).
A model-supplied `document_id` outside that map is never queried, so cross-course
access and historical versions are excluded structurally, not by prompt politeness.

`EvidenceRegistry` assigns one stable citation index per `chunk_id` across all tool
calls of one turn, so `[n]` in the final answer maps back to a real chunk.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.clients import embedding, search
from app.clients.embedding import EmbeddingError
from app.clients.search import SearchError
from app.core.config import Settings
from app.db.connection import connect

logger = logging.getLogger(__name__)

MAX_READ_LIMIT = 25
MAX_READ_CHARS = 10000
MAX_SEARCH_TOP_K = 12
MAX_KEYWORD_LIMIT = 20
MAX_OUTLINE_LIMIT = 100


class EvidenceRegistry:
    """Stable, turn-wide mapping from `[n]` to real chunk snapshots."""

    def __init__(self, max_size: int = 200) -> None:
        self.max_size = max(1, max_size)
        self.contexts: list[dict[str, Any]] = []
        self._index_by_chunk: dict[int, int] = {}

    def register(self, chunk: dict[str, Any], document_version: int | None) -> tuple[int, bool]:
        """Return `(index, is_new)`. `index == 0` means the registry is full."""
        chunk_id = int(chunk["chunk_id"])
        existing = self._index_by_chunk.get(chunk_id)
        if existing is not None:
            return existing, False
        if len(self.contexts) >= self.max_size:
            return 0, False
        index = len(self.contexts) + 1
        self._index_by_chunk[chunk_id] = index
        self.contexts.append(
            {
                "chunk_id": chunk_id,
                "document_id": int(chunk["document_id"]),
                "document_title": chunk.get("document_title") or "",
                "locator": chunk.get("locator") or "",
                "page": chunk.get("page"),
                "slide": chunk.get("slide"),
                "content": chunk.get("content") or "",
                "document_version": document_version,
                "seq": chunk.get("seq"),
                "kind": chunk.get("kind", "text"),
                "visual_id": chunk.get("visual_id"),
                "source_span": chunk.get("source_span"),
            }
        )
        return index, True


@dataclass
class ToolResult:
    content: str
    is_error: bool = False
    detail: str = ""


@dataclass
class ToolContext:
    course_id: int
    settings: Settings
    versions: dict[int, int]
    registry: EvidenceRegistry
    cache: dict[str, tuple[int, ToolResult]] = field(default_factory=dict)
    sequence: int = 0

    @property
    def allowed_document_ids(self) -> list[int]:
        return sorted(self.versions)


@dataclass(frozen=True)
class ToolSpec:
    name: str
    label: str
    description: str
    parameters: dict[str, Any]
    handler: Callable[..., ToolResult]

    @property
    def schema(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


class Toolbox:
    """Explicit tool registry installed on a `CourseAgent`."""

    def __init__(self, specs: list[ToolSpec] | None = None) -> None:
        self._specs: dict[str, ToolSpec] = {}
        for spec in specs or []:
            self.register(spec)

    def register(self, spec: ToolSpec) -> None:
        self._specs[spec.name] = spec

    def schemas(self) -> list[dict[str, Any]]:
        return [spec.schema for spec in self._specs.values()]

    def label_for(self, name: str) -> str:
        spec = self._specs.get(name)
        return spec.label if spec else "未知工具"

    def prompt_catalog(self) -> str:
        lines = []
        for spec in self._specs.values():
            required = spec.parameters.get("required", [])
            props = spec.parameters.get("properties", {})
            args_hint = ", ".join(
                f"{k}{'' if k in required else '?'}: {props[k].get('type', 'any')}"
                for k in props
            )
            lines.append(f"- {spec.name}（{args_hint}）：{spec.description}")
        return "\n".join(lines)

    def execute(self, name: str, arguments: dict[str, Any] | None, ctx: ToolContext) -> ToolResult:
        spec = self._specs.get(name)
        if spec is None:
            available = "、".join(self._specs)
            return ToolResult(
                content=f"未找到工具 {name!r}。可用工具只有：{available}。请改用上述工具名。",
                is_error=True,
                detail=f"未知工具 {name or '(空)'}",
            )
        args = arguments if isinstance(arguments, dict) else {}
        cache_key = ""
        try:
            cache_key = name + ":" + json.dumps(args, sort_keys=True, ensure_ascii=False)
        except (TypeError, ValueError):
            cache_key = ""
        if cache_key and cache_key in ctx.cache:
            prev_seq, cached = ctx.cache[cache_key]
            return ToolResult(
                content=f"（第 {prev_seq} 次调用已执行过完全相同的参数，直接复用缓存结果，未重复检索/读取）\n\n{cached.content}",
                is_error=cached.is_error,
                detail=f"复用结果：{cached.detail}",
            )
        ctx.sequence += 1
        current_seq = ctx.sequence
        try:
            result = spec.handler(args, ctx)
        except (EmbeddingError, SearchError) as exc:
            return ToolResult(content=f"检索服务暂时不可用：{exc}", is_error=True, detail="检索服务异常")
        except Exception:
            logger.exception("course tool %s failed", name)
            return ToolResult(
                content="工具执行出现内部错误，请调整参数后重试或换用其他工具。",
                is_error=True,
                detail="工具执行异常",
            )
        if cache_key and not result.is_error:
            ctx.cache[cache_key] = (current_seq, result)
        return result


def _as_int(value: Any, default: int) -> int:
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        try:
            return int(value.strip())
        except ValueError:
            return default
    return default


def _clamp(value: Any, default: int, low: int, high: int) -> int:
    number = _as_int(value, default)
    return max(low, min(high, number))


def _allowed_ids(args: dict[str, Any], ctx: ToolContext) -> tuple[list[int], bool]:
    """Resolve optional `document_ids` filter against allowed current documents.

    Returns `(ids, explicitly_scoped)`. `explicitly_scoped=True` with empty `ids`
    means the caller asked only for disallowed documents.
    """
    raw = args.get("document_ids")
    if raw is None or raw == []:
        return ctx.allowed_document_ids, False
    if not isinstance(raw, list):
        raw = [raw]
    requested = {doc_id for item in raw if (doc_id := _as_int(item, -1)) > 0}
    allowed = sorted(requested & set(ctx.versions))
    return allowed, True


def _format_chunks(chunks: list[dict[str, Any]], ctx: ToolContext) -> str:
    blocks: list[str] = []
    overflow = 0
    for chunk in chunks:
        index, is_new = ctx.registry.register(chunk, ctx.versions.get(int(chunk["document_id"])))
        seq = chunk.get("seq")
        seq_text = f"（seq={seq}）" if seq is not None else ""
        header = f"[{index}]《{chunk['document_title']}》{chunk['locator']}{seq_text}" if index else (
            f"《{chunk['document_title']}》{chunk['locator']}{seq_text}（证据编号池已满，未分配引用编号，请勿引用本条）"
        )
        tag = "" if is_new else "（同前次已读）"
        kind = chunk.get("kind")
        if kind in ("visual", "visual_uncertain"):
            tag += f"【图片识别 · {chunk.get('source_span') or ''}】"
            if kind == "visual_uncertain":
                tag += "【部分信息未确认，仅供核对，禁止据此确答或出题】"
        elif kind == "table":
            tag += "【原生表格】"
        blocks.append(f"{header}{tag}\n{chunk['content']}")
        if not index:
            overflow += 1
    text = "\n\n".join(blocks)
    if overflow:
        text += f"\n\n（注意：本轮已有 {len(ctx.registry.contexts)} 个证据编号达到上限，{overflow} 段未分配编号的内容仅作参考，不可为其编造 [n] 引用。）"
    return text


def _list_documents(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    keyword = str(args.get("keyword") or "").strip()[:80]
    if not ctx.versions:
        return ToolResult(content="当前课程暂无已就绪且启用的文档。", detail="无可用文档")
    ids = ctx.allowed_document_ids
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, filename, version, chunk_count, vision_status
            FROM documents
            WHERE course_id = %s AND id = ANY(%s) AND is_current AND status = 'ready' AND NOT deleting
              AND (%s = '' OR position(lower(%s) in lower(filename)) > 0)
            ORDER BY id
            """,
            (ctx.course_id, ids, keyword, keyword),
        ).fetchall()
        doc_ids = [row["id"] for row in rows]
        previews: dict[int, list[str]] = {doc_id: [] for doc_id in doc_ids}
        if doc_ids:
            prev_rows = conn.execute(
                """
                SELECT document_id, seq, left(content, 60) AS preview
                FROM chunks
                WHERE course_id = %s AND document_id = ANY(%s) AND seq < 3
                ORDER BY document_id, seq
                """,
                (ctx.course_id, doc_ids),
            ).fetchall()
            for pr in prev_rows:
                previews[pr["document_id"]].append(pr["preview"])

    if not rows:
        return ToolResult(
            content=f"没有找到文件名包含「{keyword}」的已就绪资料。可去掉 keyword 查看全部资料列表。",
            detail=f"未找到文件名含「{keyword}」的资料",
        )
    lines = ["当前课程已启用的资料列表（仅当前版本，可直接把 id 作为 document_id 传给大纲/阅读/检索工具）："]
    for row in rows:
        hint = "；".join(p for p in previews[row["id"]] if p)[:100]
        lines.append(
            f"- document_id={row['id']} 《{row['filename']}》（版本 v{row['version']}，{row['chunk_count']} 个切片）\n"
            f"  视觉解析：{row['vision_status']}。开头内容预览：{hint}"
        )
    return ToolResult(
        content="\n".join(lines),
        detail=f"找到 {len(rows)} 份已就绪资料" + (f"（关键词「{keyword}」）" if keyword else ""),
    )


def _get_document_outline(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    doc_id = _as_int(args.get("document_id"), -1)
    if doc_id not in ctx.versions:
        return ToolResult(
            content=f"未找到文档 document_id={args.get('document_id')}，或该文档不是当前课程已启用的当前版本。请先用 list_documents 确认有效 document_id。",
            is_error=False,
            detail=f"文档 {args.get('document_id')} 不在当前可用资料内",
        )
    offset = _clamp(args.get("offset"), 0, 0, 100000)
    limit = _clamp(args.get("limit"), 80, 1, MAX_OUTLINE_LIMIT)
    with connect() as conn:
        doc = conn.execute(
            "SELECT filename FROM documents WHERE id=%s AND course_id=%s AND is_current AND status='ready' AND NOT deleting",
            (doc_id, ctx.course_id),
        ).fetchone()
        if not doc:
            return ToolResult(content="文档已切换或删除", detail="文档不可用")
        total_row = conn.execute(
            "SELECT count(*) AS n FROM chunks WHERE document_id=%s AND course_id=%s",
            (doc_id, ctx.course_id),
        ).fetchone()
        rows = conn.execute(
            """
            SELECT seq, locator, kind, left(content, 60) AS preview
            FROM chunks
            WHERE document_id=%s AND course_id=%s
            ORDER BY seq
            OFFSET %s LIMIT %s
            """,
            (doc_id, ctx.course_id, offset, limit),
        ).fetchall()
    total = int(total_row["n"]) if total_row else 0
    filename = doc["filename"] if doc else str(doc_id)
    lines = [
        f"《{filename}》（document_id={doc_id}）目录索引：共 {total} 个切片，当前显示 seq {offset} 起的 {len(rows)} 项。"
    ]
    for row in rows:
        preview = " ".join(str(row["preview"]).split())
        lines.append(f"seq={row['seq']} | {row['locator']} | {row['kind']} | {preview}")
    next_offset = offset + len(rows)
    has_more = next_offset < total
    lines.append(
        f"has_more={'true' if has_more else 'false'}；next_offset={next_offset}。"
        "目录摘要仅供定位；要生成复习内容或引用观点，请用 read_document 读取具体区间原文。"
    )
    return ToolResult(
        content="\n".join(lines),
        detail=f"《{filename}》目录（{total} 切片，显示 {offset}–{max(offset, next_offset - 1)}）",
    )


def _read_document(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    doc_id = _as_int(args.get("document_id"), -1)
    if doc_id not in ctx.versions:
        return ToolResult(
            content=f"未找到文档 document_id={args.get('document_id')}，或该文档不是当前课程已启用的当前版本。请先用 list_documents 确认有效 document_id。",
            detail=f"文档 {args.get('document_id')} 不在当前可用资料内",
        )
    start_seq = _clamp(args.get("start_seq"), 0, 0, 100000)
    limit = _clamp(args.get("limit"), 12, 1, MAX_READ_LIMIT)
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT c.id AS chunk_id, c.document_id, d.filename AS document_title,
                   c.seq, c.locator, c.page, c.slide, c.content, c.kind, c.visual_id, c.source_span
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.document_id=%s AND c.course_id=%s AND c.seq >= %s
              AND d.course_id=%s AND d.is_current AND d.status='ready' AND NOT d.deleting
            ORDER BY c.seq
            LIMIT %s
            """,
            (doc_id, ctx.course_id, start_seq, ctx.course_id, limit + 1),
        ).fetchall()
    if not rows:
        return ToolResult(
            content=f"从 seq={start_seq} 起没有更多切片（可能已到文档末尾）。请调小 start_seq 或先查看 get_document_outline 确认总切片数。",
            detail=f"start_seq={start_seq} 已到文档末尾",
        )

    selected: list[dict[str, Any]] = []
    char_count = 0
    for row in rows[:limit]:
        size = len(row["content"]) + 80
        if selected and char_count + size > MAX_READ_CHARS:
            break
        selected.append(row)
        char_count += size
    has_more = len(selected) < len(rows) or len(rows) == limit + 1
    # If we truncated because of character budget, check whether more rows remain after selected.
    last_seq = int(selected[-1]["seq"])
    if not has_more:
        with connect() as conn:
            more = conn.execute(
                "SELECT 1 FROM chunks WHERE document_id=%s AND course_id=%s AND seq > %s LIMIT 1",
                (doc_id, ctx.course_id, last_seq),
            ).fetchone()
        has_more = more is not None
    next_seq = last_seq + 1
    body = _format_chunks(selected, ctx)
    footer = (
        f"\n\n[读取进度] 本次返回 seq {selected[0]['seq']}–{last_seq}（{len(selected)} 段）；"
        f"has_more={'true' if has_more else 'false'}；next_start_seq={next_seq}。"
        "以上每段开头的 [n] 是全局引用编号，回答引用观点时请使用对应编号。"
    )
    return ToolResult(
        content=body + footer,
        detail=f"《{selected[0]['document_title']}》seq {selected[0]['seq']}–{last_seq}（{len(selected)} 段）",
    )


def _search_hybrid(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    query = str(args.get("query") or "").strip()[:300]
    if not query:
        return ToolResult(content="query 不能为空。请提炼具体知识点关键词作为 query。", is_error=True, detail="缺少 query")
    top_k = _clamp(args.get("top_k"), ctx.settings.retrieval_top_k, 1, MAX_SEARCH_TOP_K)
    doc_ids, explicit_scope = _allowed_ids(args, ctx)
    if explicit_scope and not doc_ids:
        return ToolResult(
            content="指定的 document_ids 均不属于当前课程已启用的当前版本，未执行检索。请用 list_documents 获取有效 document_id。",
            detail="限定的文档范围无效",
        )
    if not doc_ids:
        return ToolResult(content="当前课程没有可检索的资料。", detail="无可用资料")

    query_vector = embedding.embed_query(query)
    hits = search.search_hybrid(
        course_id=ctx.course_id,
        query_text=query,
        query_vector=query_vector,
        document_ids=doc_ids,
        candidate_k=ctx.settings.retrieval_candidate_k,
        top_k=top_k,
    )
    # ES ranks IDs. Read evidence and media binding from the current PG version only.
    if hits:
        chunk_ids = [int(h["chunk_id"]) for h in hits]
        with connect() as conn:
            rows = conn.execute(
                """SELECT c.id AS chunk_id, c.document_id, d.filename AS document_title,
                          c.seq, c.locator, c.page, c.slide, c.content, c.kind, c.visual_id, c.source_span
                   FROM chunks c JOIN documents d ON d.id=c.document_id AND d.course_id=c.course_id
                   WHERE c.course_id=%s AND c.id=ANY(%s) AND d.id=ANY(%s)
                     AND d.is_current AND d.status='ready' AND NOT d.deleting""",
                (ctx.course_id, chunk_ids, doc_ids),
            ).fetchall()
        by_id = {r["chunk_id"]: r for r in rows}
        hits = [by_id[cid] for cid in chunk_ids if cid in by_id]
    if not hits:
        text = (
            f"混合检索「{query}」未召回任何切片。建议：1) 换成更短的核心术语重试；"
            "2) 用 search_keyword 精确查词；3) 用 list_documents / get_document_outline / read_document 直接浏览资料。"
        )
        return ToolResult(content=text, detail=f"混合检索「{query}」无命中")
    body = _format_chunks(hits, ctx)
    text = f"混合检索「{query}」召回 {len(hits)} 个相关切片（相关度排序，不保证原文连续）：\n\n{body}"
    return ToolResult(content=text, detail=f"混合检索「{query}」命中 {len(hits)} 段")


def _search_keyword(args: dict[str, Any], ctx: ToolContext) -> ToolResult:
    keyword = str(args.get("keyword") or "").strip()[:100]
    if not keyword:
        return ToolResult(content="keyword 不能为空。请提供要精确匹配的术语、缩写或关键词。", is_error=True, detail="缺少 keyword")
    limit = _clamp(args.get("limit"), 10, 1, MAX_KEYWORD_LIMIT)
    doc_ids, explicit_scope = _allowed_ids(args, ctx)
    if explicit_scope and not doc_ids:
        return ToolResult(
            content="指定的 document_ids 均不属于当前课程已启用的当前版本，未执行查找。",
            detail="限定的文档范围无效",
        )
    if not doc_ids:
        return ToolResult(content="当前课程没有可检索的资料。", detail="无可用资料")

    with connect() as conn:
        rows = conn.execute(
            """
            SELECT c.id AS chunk_id, c.document_id, d.filename AS document_title,
                   c.seq, c.locator, c.page, c.slide, c.content, c.kind, c.visual_id, c.source_span
            FROM chunks c
            JOIN documents d ON d.id = c.document_id
            WHERE c.course_id = %s AND c.document_id = ANY(%s)
              AND position(lower(%s) in lower(c.content)) > 0
              AND d.course_id = %s AND d.is_current AND d.status = 'ready' AND NOT d.deleting
            ORDER BY c.document_id, c.seq
            LIMIT %s
            """,
            (ctx.course_id, doc_ids, keyword, ctx.course_id, limit),
        ).fetchall()
    if not rows:
        text = f"精确查找「{keyword}」未找到包含该原文子串的切片（不区分大小写、按连续子串匹配）。可换用更短的关键词或 search_hybrid 语义检索。"
        return ToolResult(content=text, detail=f"精确查找「{keyword}」无命中")
    body = _format_chunks(list(rows), ctx)
    text = f"精确查找「{keyword}」找到 {len(rows)} 个切片（按文档与原文顺序）：\n\n{body}"
    return ToolResult(content=text, detail=f"精确查找「{keyword}」命中 {len(rows)} 段")


def build_default_toolbox() -> Toolbox:
    """Install the default set of course tools on an agent."""
    return Toolbox(
        [
            ToolSpec(
                name="list_documents",
                label="查看资料列表",
                description=(
                    "列出当前课程所有已启用（当前版本、已解析完成）的资料：document_id、文件名、版本、切片数和开头预览。"
                    "当需要了解课程有哪些课件、或用户要求复习某主题但不确定对应哪份资料时使用；混合检索无法替代资料清单。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "keyword": {
                            "type": "string",
                            "description": "可选，按文件名子串过滤（如“测试”“边界值”）。不填返回全部。",
                        }
                    },
                },
                handler=_list_documents,
            ),
            ToolSpec(
                name="get_document_outline",
                label="查看文档大纲",
                description=(
                    "按原文顺序查看某份文档的切片索引目录（seq、页码/幻灯片/章节定位、前 60 字预览、总切片数与 next_offset）。"
                    "适合系统复习、串讲、总结前先看结构骨架。注意：目录摘要不是原文，不能据此编造细节或引用，需再用 read_document 读取原文。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "document_id": {"type": "integer", "description": "来自 list_documents 或课程资料概览的文档 ID"},
                        "offset": {"type": "integer", "description": "起始切片序号偏移，默认 0"},
                        "limit": {"type": "integer", "description": "本次最多返回多少条目录项，默认 80，上限 100"},
                    },
                    "required": ["document_id"],
                },
                handler=_get_document_outline,
            ),
            ToolSpec(
                name="read_document",
                label="阅读文档原文",
                description=(
                    "按原文连续顺序读取某份文档从 start_seq 开始的若干切片完整原文（每段带全局引用编号 [n]）。"
                    "这是系统复习、串讲某章节、整份课件通读的核心工具；根据返回的 has_more 和 next_start_seq 可继续往下翻页读取。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "document_id": {"type": "integer", "description": "目标文档 ID（仅限当前课程当前版本）"},
                        "start_seq": {"type": "integer", "description": "起始切片序号 seq（从 0 开始），默认 0。续读传上次返回的 next_start_seq"},
                        "limit": {"type": "integer", "description": "读取切片数量，默认 12，范围 1–25"},
                    },
                    "required": ["document_id"],
                },
                handler=_read_document,
            ),
            ToolSpec(
                name="search_hybrid",
                label="混合检索",
                description=(
                    "BM25 全文 + 向量语义混合检索（RRF 融合），支持自定义精炼检索词 query 和限定 document_ids。"
                    "适合用户问某块具体知识点、概念定义、方法对比或原理细节。注意：不适合单独应付“帮我复习整门课/总结一下课件”这类宽泛任务，"
                    "宽泛复习应优先使用 list_documents + get_document_outline + read_document。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {
                            "type": "string",
                            "description": "提炼后的具体检索关键词或问题（去掉“帮我”“复习一下”等动作词，聚焦知识点）",
                        },
                        "document_ids": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "可选，只在指定文档 ID 范围内检索；不填则在全课程当前版本内检索",
                        },
                        "top_k": {"type": "integer", "description": "返回条数，默认 8，范围 1–12"},
                    },
                    "required": ["query"],
                },
                handler=_search_hybrid,
            ),
            ToolSpec(
                name="search_keyword",
                label="精确关键词查找",
                description=(
                    "在 PostgreSQL 切片原文中按精确连续子串查找（不区分大小写，不消耗 Embedding 额度），按原文顺序返回完整切片。"
                    "适合精确缩写、术语、函数名、特定题号或符号（如 MC/DC、NextDate、SATM），或混合检索召回不到精确字面词时使用。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "keyword": {"type": "string", "description": "要精确匹配的连续文本片段"},
                        "document_ids": {
                            "type": "array",
                            "items": {"type": "integer"},
                            "description": "可选，限定文档 ID 范围",
                        },
                        "limit": {"type": "integer", "description": "最多返回条数，默认 10，上限 20"},
                    },
                    "required": ["keyword"],
                },
                handler=_search_keyword,
            ),
        ]
    )
