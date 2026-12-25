import logging
import mimetypes
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, UploadFile

from app.clients import storage
from app.clients.storage import StorageError
from app.core.access import get_owned_course, get_owned_document
from app.core.config import get_settings
from app.core.deps import CurrentUser
from app.db.connection import connect
from app.ingest.parsers import SUPPORTED_EXTENSIONS
from app.ingest.pipeline import ingest_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1", tags=["documents"])

DOCUMENT_COLUMNS = """
    id, course_id, filename, content_type, size_bytes, status, error,
    chunk_count, created_at, updated_at
"""


def _view(row: dict) -> dict:
    return {
        "id": row["id"],
        "course_id": row["course_id"],
        "filename": row["filename"],
        "content_type": row["content_type"],
        "size_bytes": row["size_bytes"],
        "status": row["status"],
        "error": row["error"],
        "chunk_count": row["chunk_count"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.post("/courses/{course_id}/documents", status_code=202)
def upload_document(
    course_id: int,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> dict:
    settings = get_settings()
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
    original_name = (file.filename or "").replace("\\", "/")
    filename = Path(original_name).name
    if not filename:
        raise HTTPException(status_code=400, detail="缺少文件名")
    extension = Path(filename).suffix.lower()
    if extension not in SUPPORTED_EXTENSIONS:
        raise HTTPException(status_code=400, detail="仅支持 PDF、Markdown、PPTX、DOCX 文件")
    data = file.file.read(settings.max_upload_bytes + 1)
    if len(data) > settings.max_upload_bytes:
        raise HTTPException(status_code=413, detail="文件大小超过限制")
    if not data:
        raise HTTPException(status_code=400, detail="文件内容为空")
    content_type = (
        file.content_type
        or mimetypes.guess_type(filename)[0]
        or "application/octet-stream"
    )
    object_key = f"documents/{uuid4().hex}{extension}"
    try:
        storage.put_document(object_key, data, content_type)
    except StorageError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from None
    try:
        with connect() as conn:
            row = conn.execute(
                f"""
                INSERT INTO documents
                    (course_id, filename, object_key, content_type, size_bytes, status)
                VALUES (%s, %s, %s, %s, %s, 'processing')
                RETURNING {DOCUMENT_COLUMNS}
                """,
                (course_id, filename, object_key, content_type, len(data)),
            ).fetchone()
    except Exception:
        try:
            storage.remove_document(object_key)
        except Exception:
            logger.warning("could not remove orphan MinIO object %s", object_key)
        raise
    background_tasks.add_task(ingest_document, row["id"])
    return _view(row)


@router.get("/courses/{course_id}/documents")
def list_documents(course_id: int, user: CurrentUser) -> list[dict]:
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        rows = conn.execute(
            f"""
            SELECT {DOCUMENT_COLUMNS}
            FROM documents WHERE course_id = %s ORDER BY id DESC
            """,
            (course_id,),
        ).fetchall()
    return [_view(row) for row in rows]


@router.post("/documents/{document_id}/retry", status_code=202)
def retry_document(
    document_id: int,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
) -> dict:
    with connect() as conn:
        get_owned_document(conn, user["id"], document_id)
        row = conn.execute(
            f"""
            UPDATE documents
            SET status = 'processing', error = NULL, chunk_count = 0, updated_at = now()
            WHERE id = %s AND status = 'failed'
            RETURNING {DOCUMENT_COLUMNS}
            """,
            (document_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="只有失败的文档可以重试")
    background_tasks.add_task(ingest_document, document_id)
    return _view(row)
