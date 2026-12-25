from enum import StrEnum

from app.domain.models import ModelProfileStatus, ModelProtocol, ModelPurpose


class AnswerMode(StrEnum):
    COURSE_ONLY = "COURSE_ONLY"
    COURSE_WITH_GENERAL_KNOWLEDGE = "COURSE_WITH_GENERAL_KNOWLEDGE"


class DocumentVersionState(StrEnum):
    UPLOADING = "UPLOADING"
    QUEUED = "QUEUED"
    PARSING = "PARSING"
    CHUNKING = "CHUNKING"
    EMBEDDING = "EMBEDDING"
    INDEXING = "INDEXING"
    READY = "READY"
    ACTIVE = "ACTIVE"
    RETIRING = "RETIRING"
    ARCHIVED = "ARCHIVED"
    FAILED = "FAILED"


class JobState(StrEnum):
    PENDING = "PENDING"
    LEASED = "LEASED"
    RETRY_WAIT = "RETRY_WAIT"
    SUCCEEDED = "SUCCEEDED"
    FAILED = "FAILED"
    DEAD_LETTER = "DEAD_LETTER"
    CANCELLED = "CANCELLED"
