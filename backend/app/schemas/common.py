from typing import Generic, TypeVar
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class CamelModel(BaseModel):
    """The API contract uses snake_case and rejects client-only fields."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, strict=True)


T = TypeVar("T")


class CursorPage(CamelModel, Generic[T]):
    items: list[T]
    next_cursor: str | None = None
    has_more: bool = False


class AuthenticatedUser(CamelModel):
    user_id: UUID
    session_id: UUID
    csrf_verified: bool


class CourseContext(CamelModel):
    owner_id: UUID
    course_id: UUID
    embedding_profile: str = Field(min_length=1, max_length=128)


class DocumentContext(CamelModel):
    owner_id: UUID
    course_id: UUID
    document_id: UUID
    document_version_id: UUID


class PaginationQuery(CamelModel):
    limit: int = Field(default=20, ge=1, le=100)
    cursor: str | None = Field(default=None, max_length=4096)


class EmptyRequest(CamelModel):
    pass
