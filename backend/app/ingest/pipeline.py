import logging
import re

from psycopg.types.json import Jsonb

from app.clients import embedding, search, storage
from app.clients.embedding import EmbeddingError
from app.clients.search import SearchError
from app.clients.storage import StorageError
from app.db.connection import connect
from app.ingest.chunking import chunk_sections
from app.ingest.enrichment import enrich
from app.ingest.parsers import DocumentParseError, parse_document

logger = logging.getLogger(__name__)


def _mark_failed(document_id: int, message: str) -> None:
    try:
        with connect() as conn:
            conn.execute(
                """
                UPDATE documents
                SET status = 'failed', vision_status=CASE WHEN vision_mode='basic' THEN 'off' ELSE 'failed' END, error = %s, chunk_count = 0, updated_at = now()
                WHERE id = %s
                """,
                (message[:1000], document_id),
            )
    except Exception:
        logger.exception("could not mark document %s as failed", document_id)


def _cleanup_partial(document_id: int) -> None:
    try:
        search.delete_document_chunks(document_id)
    except Exception:
        logger.warning("could not clean Elasticsearch chunks for document %s", document_id)
    try:
        with connect() as conn:
            conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
    except Exception:
        logger.warning("could not clean PostgreSQL chunks for document %s", document_id)


def _fail(document_id: int, message: str) -> None:
    _cleanup_partial(document_id)
    _mark_failed(document_id, message)


def _run(document_id: int) -> None:
    with connect() as conn:
        document = conn.execute(
            """
            SELECT d.id, d.course_id, d.filename, d.object_key, d.series_id, d.vision_mode,
                   c.owner_id, v.model, v.base_url, v.api_key_ciphertext
            FROM documents d JOIN courses c ON c.id=d.course_id
            LEFT JOIN vision_model_settings v ON v.user_id=c.owner_id
            WHERE d.id = %s AND d.status='processing' AND NOT d.deleting
            """,
            (document_id,),
        ).fetchone()
    if document is None:
        return
    data = storage.get_document(document["object_key"])
    visual = document["vision_mode"] != "basic"
    sections = parse_document(document["filename"], data, visual=visual)
    if visual:
        drafts, state, stats = enrich(document, data, sections)
    else:
        drafts, state, stats = chunk_sections(sections), "off", {}
    if document["filename"].lower().endswith((".md", ".markdown")) and any(
        re.search(r"!\[.*?\]\(|<img\b", s.text, re.I) for s in sections
    ):
        stats["warning"] = "Markdown 引用的图片未随文件上传，未读取外部资源"
    if not drafts:
        raise DocumentParseError("文档没有可索引的文本内容")
    vectors = embedding.embed_texts([draft.content for draft in drafts])
    if len(vectors) != len(drafts):
        raise EmbeddingError("Embedding 向量数量与切片数量不一致")

    search.ensure_index()
    search.delete_document_chunks(document_id)
    stored: list[dict] = []
    with connect() as conn:
        conn.execute("DELETE FROM chunks WHERE document_id = %s", (document_id,))
        for seq, (draft, vector) in enumerate(zip(drafts, vectors, strict=True)):
            row = conn.execute(
                """
                INSERT INTO chunks (document_id, course_id, seq, content, locator, page, slide,
                                    kind, visual_id, source_span)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    document_id,
                    document["course_id"],
                    seq,
                    draft.content,
                    draft.locator,
                    draft.page,
                    draft.slide,
                    draft.kind,
                    draft.visual_id,
                    draft.source_span,
                ),
            ).fetchone()
            stored.append(
                {
                    "chunk_id": row["id"],
                    "course_id": document["course_id"],
                    "document_id": document_id,
                    "document_title": document["filename"],
                    "locator": draft.locator,
                    "page": draft.page,
                    "slide": draft.slide,
                    "content": draft.content,
                    "embedding": vector,
                }
            )
    search.index_chunks(stored)
    with connect() as conn:
        key = (document["course_id"], document["series_id"])
        current = conn.execute(
            "SELECT id FROM documents WHERE course_id=%s AND series_id=%s AND is_current FOR UPDATE",
            key,
        ).fetchone()
        activate = not current or state != "partial"
        if activate and current:
            conn.execute("UPDATE documents SET is_current=false WHERE id=%s", (current["id"],))
        conn.execute(
            """UPDATE documents SET is_current=%s, status='ready', error=NULL, chunk_count=%s,
               vision_status=%s, vision_stats=%s, updated_at=now() WHERE id=%s""",
            (activate, len(stored), state, Jsonb(stats), document_id),
        )
    logger.info("document %s ingested (%s chunks)", document_id, len(stored))


def ingest_document(document_id: int) -> None:
    """Parse, chunk, embed and index one document. Never raises into the background task."""
    # Session lock is released even when the worker process dies. Negative IDs
    # keep these locks separate from the per-user memory extraction locks.
    with connect(autocommit=True) as lock:
        acquired = lock.execute("SELECT pg_try_advisory_lock(%s::bigint) AS ok",
                                (-document_id,)).fetchone()["ok"]
        if not acquired:
            return
        try:
            _run(document_id)
        except (DocumentParseError, EmbeddingError, StorageError, SearchError) as exc:
            _fail(document_id, str(exc))
        except Exception:
            logger.exception("unexpected ingestion failure for document %s", document_id)
            _fail(document_id, "文档处理失败，请稍后重试")
