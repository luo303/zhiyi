from typing import Any

from fastapi import HTTPException
import psycopg


def get_owned_course(
    conn: psycopg.Connection, owner_id: int, course_id: int
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT id, owner_id, title, description, created_at, updated_at
        FROM courses WHERE id = %s AND owner_id = %s
        """,
        (course_id, owner_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="课程不存在")
    return row


def get_owned_document(
    conn: psycopg.Connection, owner_id: int, document_id: int
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT d.id, d.course_id, d.filename, d.object_key, d.content_type,
               d.series_id, d.version, d.deleting, d.size_bytes, d.status, d.error, d.chunk_count,
               d.created_at, d.updated_at
        FROM documents d
        JOIN courses c ON c.id = d.course_id
        WHERE d.id = %s AND c.owner_id = %s
        """,
        (document_id, owner_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="文档不存在")
    return row


def get_owned_conversation(
    conn: psycopg.Connection, owner_id: int, conversation_id: int
) -> dict[str, Any]:
    row = conn.execute(
        """
        SELECT cv.id, cv.course_id, cv.title, cv.created_at, cv.updated_at,
               c.title AS course_title
        FROM conversations cv
        JOIN courses c ON c.id = cv.course_id
        WHERE cv.id = %s AND cv.owner_id = %s AND c.owner_id = %s
        """,
        (conversation_id, owner_id, owner_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="会话不存在")
    return row
