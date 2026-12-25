from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from app.core.access import get_owned_course
from app.core.deps import CurrentUser
from app.db.connection import connect

router = APIRouter(prefix="/api/v1/courses", tags=["courses"])


class CourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=500)


def _view(row: dict) -> dict:
    return {
        "id": row["id"],
        "title": row["title"],
        "description": row["description"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


@router.post("", status_code=201)
def create_course(body: CourseCreate, user: CurrentUser) -> dict:
    title = body.title.strip()
    if not title:
        raise HTTPException(status_code=422, detail="课程名称不能为空")
    with connect() as conn:
        row = conn.execute(
            """
            INSERT INTO courses (owner_id, title, description)
            VALUES (%s, %s, %s)
            RETURNING id, title, description, created_at, updated_at
            """,
            (user["id"], title, body.description.strip()),
        ).fetchone()
    return _view(row)


@router.get("")
def list_courses(user: CurrentUser) -> list[dict]:
    with connect() as conn:
        rows = conn.execute(
            """
            SELECT id, title, description, created_at, updated_at
            FROM courses WHERE owner_id = %s ORDER BY id DESC
            """,
            (user["id"],),
        ).fetchall()
    return [_view(row) for row in rows]


@router.get("/{course_id}")
def get_course(course_id: int, user: CurrentUser) -> dict:
    with connect() as conn:
        row = get_owned_course(conn, user["id"], course_id)
    return _view(row)
