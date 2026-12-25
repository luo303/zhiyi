from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator

from app.domain.jobs import validate_job_payload
from app.schemas.enums import JobState

TaskType = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[a-z][a-z0-9_]{0,63}$")
]
AggregateType = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=40, pattern=r"^[a-z][a-z0-9_]{0,39}$")
]
EventType = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=64, pattern=r"^[A-Z][A-Z0-9_]{0,63}$")
]
IdempotencyKey = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True,
        min_length=1,
        max_length=160,
        pattern=r"^[^\x00-\x1f\x7f]+$",
    ),
]


class NewOutboxEvent(BaseModel):
    """Immutable committed fact linked to exactly one enqueued task."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    id: UUID | None = None
    owner_id: UUID
    course_id: UUID | None = None
    event_type: EventType
    aggregate_type: AggregateType
    aggregate_id: UUID
    generation: int = Field(ge=1, le=2147483647)
    payload: dict[str, Any] = Field(default_factory=dict)

    @field_validator("payload", mode="before")
    @classmethod
    def _safe_payload(cls, value: Any) -> dict[str, Any]:
        return validate_job_payload(value)


class NewJobTask(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    owner_id: UUID
    course_id: UUID | None = None
    task_type: TaskType
    aggregate_type: AggregateType
    aggregate_id: UUID
    idempotency_key: IdempotencyKey
    payload: dict[str, Any] = Field(default_factory=dict)
    max_attempts: int | None = Field(default=None, ge=1, le=100)

    @field_validator("payload", mode="before")
    @classmethod
    def _safe_payload(cls, value: Any) -> dict[str, Any]:
        return validate_job_payload(value)


class JobTask(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: UUID
    owner_id: UUID
    course_id: UUID | None
    task_type: str
    aggregate_type: str
    aggregate_id: UUID
    idempotency_key: str
    payload_json: dict[str, Any]
    status: JobState
    attempts: int
    max_attempts: int
    lease_owner: str | None
    lease_token: UUID | None
    lease_expires_at: datetime | None
    next_attempt_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    last_heartbeat_at: datetime | None
    last_error_code: str | None
    last_error_detail: str | None
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class ClaimedTask:
    """A worker's lease snapshot; ownership is always re-checked in the database."""

    id: UUID
    owner_id: UUID
    course_id: UUID | None
    task_type: str
    aggregate_type: str
    aggregate_id: UUID
    idempotency_key: str
    payload_json: dict[str, Any]
    attempts: int
    max_attempts: int
    lease_token: UUID
    lease_owner: str
    lease_expires_at: datetime

    @property
    def payload(self) -> dict[str, Any]:
        return self.payload_json
