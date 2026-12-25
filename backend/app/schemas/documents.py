"""Public DTOs for course documents, versions and upload results (F05)."""

from datetime import datetime
from uuid import UUID

from pydantic import Field

from app.domain.documents import DocumentVersionState
from app.schemas.common import CamelModel


class DocumentVersionSummary(CamelModel):
    id: UUID
    document_id: UUID
    version_no: int
    status: DocumentVersionState
    original_filename: str
    media_type: str
    file_extension: str
    size_bytes: int
    sha256: str
    embedding_profile: str | None = None
    failure_code: str | None = None
    created_at: datetime
    activated_at: datetime | None = None
    archived_at: datetime | None = None


class DocumentView(CamelModel):
    id: UUID
    course_id: UUID
    title: str
    status: DocumentVersionState
    current_version_id: UUID | None = None
    version: int
    latest_version: DocumentVersionSummary | None = None
    current_version: DocumentVersionSummary | None = None
    chunk_count: int = 0
    created_at: datetime
    updated_at: datetime


class DocumentUploadEntry(CamelModel):
    document_id: UUID
    version_id: UUID
    title: str
    original_filename: str
    status: DocumentVersionState
    version_no: int
    size_bytes: int
    sha256: str
    duplicate: bool


class DocumentUploadResult(CamelModel):
    items: list[DocumentUploadEntry] = Field(min_length=1, max_length=20)


class DocumentRetryResult(CamelModel):
    document_id: UUID
    version_id: UUID
    status: DocumentVersionState
    version_no: int


class DocumentDeleteResult(CamelModel):
    document_id: UUID
    status: DocumentVersionState
    deleted_at: datetime
    cleanup: str


class DocumentContentLink(CamelModel):
    version_id: UUID
    url: str
    expires_at: datetime
    media_type: str
    original_filename: str
