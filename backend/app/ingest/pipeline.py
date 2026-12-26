import logging

from app.clients import embedding, search, storage
from app.clients.embedding import EmbeddingError
from app.clients.search import SearchError
from app.clients.storage import StorageError
from app.db.connection import connect
from app.ingest.chunking import chunk_sections
from app.ingest.parsers import DocumentParseError, parse_document

logger = logging.getLogger(__name__)


def _mark_failed(document_id: int, message: str) -> None:
    try:
        with connect() as conn:
            conn.execute(
                """
                UPDATE documents
                SET status = 'failed', error = %s, chunk_count = 0, updated_at = now()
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
            SELECT id, course_id, filename, object_key, series_id
            FROM documents WHERE id = %s
            """,
            (document_id,),
        ).fetchone()
    if document is None:
        return
    data = storage.get_document(document["object_key"])
    sections = parse_document(document["filename"], data)
    drafts = chunk_sections(sections)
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
                INSERT INTO chunks (document_id, course_id, seq, content, locator, page, slide)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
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
        conn.execute(
            "UPDATE documents SET is_current=false WHERE course_id=%s AND series_id=%s AND is_current",
            (document["course_id"], document["series_id"]),
        )
        conn.execute(
            """
            UPDATE documents
            SET is_current = true, status = 'ready', error = NULL, chunk_count = %s, updated_at = now()
            WHERE id = %s
            """,
            (len(stored), document_id),
        )
    logger.info("document %s ingested (%s chunks)", document_id, len(stored))


def ingest_document(document_id: int) -> None:
    """Parse, chunk, embed and index one document. Never raises into the background task."""
    try:
        _run(document_id)
    except (DocumentParseError, EmbeddingError, StorageError, SearchError) as exc:
        _fail(document_id, str(exc))
    except Exception:
        logger.exception("unexpected ingestion failure for document %s", document_id)
        _fail(document_id, "文档处理失败，请稍后重试")
