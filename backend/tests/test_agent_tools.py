import pytest

import uuid

from app.clients import embedding as embedding_client, search as search_client
from app.core.config import get_settings
from app.db.connection import connect


def _insert_doc(course_id: int, filename: str, sections: list[str], *, current=True, status="ready") -> int:
    with connect() as conn:
        doc = conn.execute(
            """INSERT INTO documents
               (course_id, filename, content_type, size_bytes, object_key, status, is_current, version, chunk_count)
               VALUES (%s, %s, 'text/markdown', %s, %s, %s, %s, 1, %s) RETURNING id""",
            (
                course_id,
                filename,
                sum(len(s) for s in sections),
                f"agent-test-{filename}-{course_id}-{__import__('time').time_ns()}.md",
                status,
                current,
                len(sections),
            ),
        ).fetchone()
        doc_id = doc["id"]
        indexed = []
        for seq, text in enumerate(sections):
            row = conn.execute(
                """INSERT INTO chunks (document_id, course_id, seq, content, locator, slide)
                   VALUES (%s, %s, %s, %s, %s, %s) RETURNING id""",
                (doc_id, course_id, seq, text, f"第 {seq + 1} 张幻灯片", seq + 1),
            ).fetchone()
            indexed.append({
                "chunk_id": row["id"],
                "course_id": course_id,
                "document_id": doc_id,
                "document_title": filename,
                "locator": f"第 {seq + 1} 张幻灯片",
                "slide": seq + 1,
                "content": text,
                "embedding": [0.01] * 1024,
            })
    if indexed:
        search_client.ensure_index()
        search_client.index_chunks(indexed)
    return doc_id


@pytest.fixture
def agent_env(integration_env, monkeypatch):
    from app.agent.tools import EvidenceRegistry, ToolContext, build_default_toolbox

    monkeypatch.setattr(embedding_client, "embed_query", lambda text: [0.01] * 1024)
    embed_calls: list[str] = []
    real_embed = embedding_client.embed_query

    def tracking_embed(text):
        embed_calls.append(text)
        return real_embed(text)

    monkeypatch.setattr(embedding_client, "embed_query", tracking_embed)
    search_client.ensure_index()

    with connect() as conn:
        owner = conn.execute(
            "INSERT INTO users (email, password_hash) VALUES (%s, %s) RETURNING id",
            (f"agent-tools-{uuid.uuid4().hex[:10]}@example.com", "x"),
        ).fetchone()["id"]
        course_a = conn.execute(
            "INSERT INTO courses (owner_id, title, description) VALUES (%s, '软件测试', '') RETURNING id",
            (owner,),
        ).fetchone()["id"]
        course_b = conn.execute(
            "INSERT INTO courses (owner_id, title, description) VALUES (%s, '其他课程', '') RETURNING id",
            (owner,),
        ).fetchone()["id"]

    doc_overview = _insert_doc(course_a, "01软件测试概述.pptx", [
        "第1页 课程封面 软件测试 王洁",
        "第2页 软件测试的定义与目的 软件测试是为了发现错误而执行程序的过程",
        "第3页 测试原则 穷尽测试不可能 应尽早不断测试 杀虫剂效应",
    ])
    doc_boundary = _insert_doc(course_a, "03边界值测试.pptx", [
        "边界值测试封面",
        "边界值测试定义 关注输入域边界 因为错误更容易发生在边界",
        "边界值测试步骤 1 确定输入变量 2 确定取值范围 3 选取最小值略小于最小值正常值略大于最大值最大值",
        "边界值测试实例 三角形边长 a b c 边界用例设计",
    ])
    doc_old = _insert_doc(course_a, "旧版讲义.md", ["旧版本内容不应被检索"], current=False)
    doc_other = _insert_doc(course_b, "别的课程机密.pptx", ["其他课程的机密内容不应泄漏"])

    settings = get_settings()
    with connect() as conn:
        ready = conn.execute(
            """SELECT id, version FROM documents
               WHERE course_id=%s AND is_current AND status='ready' AND NOT deleting ORDER BY id""",
            (course_a,),
        ).fetchall()
    versions = {r["id"]: r["version"] for r in ready}
    ctx = ToolContext(
        course_id=course_a,
        settings=settings,
        versions=versions,
        registry=EvidenceRegistry(max_size=settings.agent_max_registry_size),
    )
    toolbox = build_default_toolbox()
    return type("Env", (), {
        "ctx": ctx,
        "toolbox": toolbox,
        "course_a": course_a,
        "course_b": course_b,
        "doc_overview": doc_overview,
        "doc_boundary": doc_boundary,
        "doc_old": doc_old,
        "doc_other": doc_other,
        "embed_calls": embed_calls,
    })()


def test_toolbox_schemas_and_unknown_tool(agent_env):
    schemas = agent_env.toolbox.schemas()
    names = {s["function"]["name"] for s in schemas}
    assert names == {
        "list_documents",
        "get_document_outline",
        "read_document",
        "search_hybrid",
        "search_keyword",
    }
    for s in schemas:
        assert s["type"] == "function"
        assert s["function"]["parameters"]["type"] == "object"

    unknown = agent_env.toolbox.execute("drop_tables", {}, agent_env.ctx)
    assert unknown.is_error
    assert "未找到工具" in unknown.content


def test_list_documents_only_returns_current_ready_docs_in_course(agent_env):
    res = agent_env.toolbox.execute("list_documents", {}, agent_env.ctx)
    assert not res.is_error
    assert "01软件测试概述.pptx" in res.content
    assert "03边界值测试.pptx" in res.content
    assert "旧版讲义" not in res.content
    assert "别的课程机密" not in res.content

    filtered = agent_env.toolbox.execute("list_documents", {"keyword": "边界"}, agent_env.ctx)
    assert "03边界值测试.pptx" in filtered.content
    assert "01软件测试概述" not in filtered.content


def test_outline_gives_seq_cursor_without_registering_partial_citations(agent_env):
    res = agent_env.toolbox.execute(
        "get_document_outline", {"document_id": agent_env.doc_boundary}, agent_env.ctx
    )
    assert not res.is_error
    assert "seq=2" in res.content or "seq | 2" in res.content or "| 2 |" in res.content
    assert "边界值测试步骤" in res.content
    assert agent_env.ctx.registry.contexts == []  # previews are not citable chunks


def test_read_document_reads_in_order_registers_citations_and_paginates(agent_env):
    res = agent_env.toolbox.execute(
        "read_document",
        {"document_id": agent_env.doc_boundary, "start_seq": 1, "limit": 2},
        agent_env.ctx,
    )
    assert not res.is_error
    assert "边界值测试定义" in res.content and "边界值测试步骤" in res.content
    assert "next_start_seq=3" in res.content
    assert len(agent_env.ctx.registry.contexts) == 2
    assert "has_more=true" in res.content

    # Overlapping read reuses existing citation indices rather than duplicating them.
    res2 = agent_env.toolbox.execute(
        "read_document",
        {"document_id": str(agent_env.doc_boundary), "start_seq": "2", "limit": 2},
        agent_env.ctx,
    )
    assert len(agent_env.ctx.registry.contexts) == 3
    assert "[2]" in res2.content  # seq=2 was index 2 in the previous read
    assert "[3]" in res2.content  # new seq=3


def test_tools_refuse_cross_course_old_version_and_processing_documents(agent_env):
    for bad_id in (agent_env.doc_other, agent_env.doc_old, 999999):
        outline = agent_env.toolbox.execute("get_document_outline", {"document_id": bad_id}, agent_env.ctx)
        read = agent_env.toolbox.execute("read_document", {"document_id": bad_id}, agent_env.ctx)
        assert "别的课程机密" not in outline.content
        assert "别的课程机密" not in read.content
        assert "未找到" in read.content

    # search_keyword with document_ids pointing to another course must return nothing from that course.
    scoped = agent_env.toolbox.execute(
        "search_keyword",
        {"keyword": "机密", "document_ids": [agent_env.doc_other]},
        agent_env.ctx,
    )
    assert "别的课程机密" not in scoped.content


def test_search_keyword_escapes_wildcards_and_maps_citations(agent_env):
    res = agent_env.toolbox.execute(
        "search_keyword", {"keyword": "杀虫剂", "document_ids": [agent_env.doc_overview]}, agent_env.ctx
    )
    assert not res.is_error
    assert "杀虫剂效应" in res.content
    assert agent_env.ctx.registry.contexts[0]["locator"] == "第 3 张幻灯片"

    literal = agent_env.toolbox.execute("search_keyword", {"keyword": "%"}, agent_env.ctx)
    assert not literal.is_error  # '%' escaped as literal, not matching every row
    assert "杀虫剂效应" not in literal.content


def test_search_hybrid_uses_refined_query_and_reuses_cache(agent_env):
    ctx = agent_env.ctx
    before = len(agent_env.embed_calls)
    res = agent_env.toolbox.execute("search_hybrid", {"query": "边界值测试 步骤", "top_k": 3}, ctx)
    assert not res.is_error
    assert len(agent_env.embed_calls) == before + 1
    assert agent_env.embed_calls[-1] == "边界值测试 步骤"
    assert ctx.registry.contexts

    # Exact same call must hit cache and not call embedding again.
    res2 = agent_env.toolbox.execute("search_hybrid", {"query": "边界值测试 步骤", "top_k": 3}, ctx)
    assert len(agent_env.embed_calls) == before + 1
    assert "复用" in res2.content or "重复" in res2.content
