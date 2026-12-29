import logging
import mimetypes
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, File, HTTPException, Response, UploadFile

from app.clients.vision import Mode
from app.clients import search, storage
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
    vision_mode, vision_status, vision_stats, chunk_count, series_id, version, is_current, deleting, created_at, updated_at
"""


def _lock_series(conn, user_id: int, document_id: int, course_id: int | None = None, *, deleting=False, recover=False):
    doc = get_owned_document(conn, user_id, document_id)
    if course_id is not None and doc["course_id"] != course_id:
        raise HTTPException(404, "文档不存在")
    key = (doc["course_id"], doc["series_id"])
    conn.execute("SELECT id FROM courses WHERE id = %s FOR UPDATE", (key[0],))
    rows = conn.execute(
        """SELECT id, version, status, deleting, object_key FROM documents
           WHERE course_id = %s AND series_id = %s ORDER BY version DESC FOR UPDATE""",
        key,
    ).fetchall()
    if not rows:
        raise HTTPException(404, "文档不存在")
    for row in rows:
        if row["status"] == "processing" and row["id"] == document_id and recover:
            acquired = conn.execute("SELECT pg_try_advisory_xact_lock(%s::bigint) AS ok",
                                    (-document_id,)).fetchone()["ok"]
            if acquired:
                row["status"] = "interrupted"
    if any(row["status"] == "processing" for row in rows):
        raise HTTPException(409, "请等待文档处理完成")
    if rows[0]["deleting"] and not deleting:
        raise HTTPException(409, "文档正在删除，请重试删除")
    return key, rows


@router.post("/courses/{course_id}/documents", status_code=202)
def upload_document(
    course_id: int,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
    file: UploadFile = File(...),
    previous_id: int | None = None,
    vision_mode: Mode | None = None,
) -> dict:
    settings = get_settings()
    with connect() as conn:
        get_owned_course(conn, user["id"], course_id)
        model = conn.execute("SELECT default_mode FROM vision_model_settings WHERE user_id=%s",
                             (user["id"],)).fetchone()
        mode = vision_mode or (model["default_mode"] if model and settings.vision_enabled else "basic")
        if mode != "basic" and (not model or not settings.vision_enabled):
            raise HTTPException(409, "请先配置视觉模型或选择基础解析")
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
            series, version = uuid4(), 1
            if previous_id is not None:
                (_, series), rows = _lock_series(conn, user["id"], previous_id, course_id)
                version = rows[0]["version"] + 1
            row = conn.execute(
                f"""
                INSERT INTO documents
                    (course_id, filename, object_key, content_type, size_bytes, status, series_id, version,
                     vision_mode, vision_status)
                VALUES (%s, %s, %s, %s, %s, 'processing', %s, %s, %s, %s)
                RETURNING {DOCUMENT_COLUMNS}
                """,
                (course_id, filename, object_key, content_type, len(data), series, version, mode,
                 "off" if mode == "basic" else "running"),
            ).fetchone()
    except Exception:
        try:
            storage.remove_document(object_key)
        except Exception:
            logger.warning("could not remove orphan MinIO object %s", object_key)
        raise
    background_tasks.add_task(ingest_document, row["id"])
    return row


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
    return rows


@router.post("/documents/{document_id}/retry", status_code=202)
def retry_document(
    document_id: int,
    background_tasks: BackgroundTasks,
    user: CurrentUser,
) -> dict:
    with connect() as conn:
        _lock_series(conn, user["id"], document_id, recover=True)
        row = conn.execute(
            f"""
            UPDATE documents
            SET status = 'processing', error = NULL, chunk_count = 0, updated_at = now(),
                vision_status=CASE WHEN vision_mode='basic' THEN 'off' ELSE 'running' END, vision_stats=DEFAULT
            WHERE id = %s AND (status = 'failed' OR (status = 'processing' AND updated_at < now() - interval '3 minutes'))
            RETURNING {DOCUMENT_COLUMNS}
            """,
            (document_id,),
        ).fetchone()
    if row is None:
        raise HTTPException(status_code=409, detail="只能重试失败或已中断超过 3 分钟的文档")
    background_tasks.add_task(ingest_document, document_id)
    return row


@router.post("/documents/{document_id}/activate")
def activate_document(document_id: int, user: CurrentUser) -> dict:
    with connect() as conn:
        key, rows = _lock_series(conn, user["id"], document_id)
        if not any(r["id"] == document_id and r["status"] == "ready" for r in rows):
            raise HTTPException(409, "只能启用已就绪的版本")
        conn.execute(
            "UPDATE documents SET is_current=false WHERE course_id=%s AND series_id=%s AND is_current",
            key,
        )
        return conn.execute(
            f"UPDATE documents SET is_current=true WHERE id=%s RETURNING {DOCUMENT_COLUMNS}",
            (document_id,),
        ).fetchone()


@router.delete("/documents/{document_id}", status_code=204)
def delete_document(document_id: int, user: CurrentUser) -> None:
    with connect() as conn:
        key, rows = _lock_series(conn, user["id"], document_id, deleting=True)
        conn.execute(
            "UPDATE documents SET deleting=true, is_current=false WHERE course_id=%s AND series_id=%s",
            key,
        )
    try:
        for row in rows:
            search.delete_document_chunks(row["id"])
            with connect() as conn:
                images = conn.execute("SELECT object_key FROM document_visuals WHERE document_id=%s",
                                      (row["id"],)).fetchall()
            for image in images:
                storage.remove_document(image["object_key"])
            storage.remove_document(row["object_key"])
    except Exception:
        raise HTTPException(503, "资料已停用，清理未完成，请重试删除") from None
    with connect() as conn:
        conn.execute("DELETE FROM documents WHERE course_id=%s AND series_id=%s AND deleting", key)


@router.post("/documents/{document_id}/reparse", status_code=202)
def reparse_document(document_id: int, user: CurrentUser, background_tasks: BackgroundTasks,
                     vision_mode: Mode | None = None) -> dict:
    from io import BytesIO
    with connect() as conn:
        doc = get_owned_document(conn, user["id"], document_id)
        _lock_series(conn, user["id"], document_id)
    try:
        data = storage.get_document(doc["object_key"])
    except StorageError:
        raise HTTPException(503, "原文件暂时无法读取") from None
    return upload_document(doc["course_id"], background_tasks, user,
                           UploadFile(BytesIO(data), filename=doc["filename"]), document_id, vision_mode)


@router.get("/documents/{document_id}/visuals/{visual_id}")
def read_visual(document_id: int, visual_id: int, user: CurrentUser):
    with connect() as conn:
        row = conn.execute(
            """SELECT v.object_key FROM document_visuals v
               JOIN documents d ON d.id=v.document_id JOIN courses c ON c.id=d.course_id
               WHERE EXISTS (SELECT 1 FROM chunks ch WHERE ch.document_id=d.id AND ch.visual_id=v.id)
                 AND v.id=%s AND d.id=%s AND c.owner_id=%s AND d.status='ready' AND NOT d.deleting""",
            (visual_id, document_id, user["id"])
        ).fetchone()
    if not row:
        raise HTTPException(404, "原图不存在")
    try:
        data = storage.get_document(row["object_key"])
    except StorageError:
        raise HTTPException(503, "原图暂时无法读取") from None
    return Response(data, media_type="image/png",
                    headers={"Cache-Control": "private, no-store", "X-Content-Type-Options": "nosniff"})
