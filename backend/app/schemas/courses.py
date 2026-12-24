from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field, StringConstraints, model_validator

from app.schemas.common import CamelModel
from app.schemas.enums import AnswerMode

Title = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=120, pattern=r"^[^\x00]+$"),
]
Description = Annotated[str, StringConstraints(max_length=2000, pattern=r"^[^\x00]*$")]
Profile = Annotated[UUID, Field(strict=False)]


class CourseCreate(CamelModel):
    title: Title
    description: Description = ""
    generation_profile_id: Profile | None = None


class VersionedUpdate(CamelModel):
    version: int | None = Field(default=None, ge=1, le=2147483647)

    @model_validator(mode="after")
    def check_fields(self) -> Self:
        if not self.model_fields_set - {"version"}:
            raise ValueError("missing changes")
        if any(
            getattr(self, key) is None for key in self.model_fields_set - {"generation_profile_id"}
        ):
            raise ValueError("unexpected null")
        return self


class CourseUpdate(VersionedUpdate):
    title: Title | None = None
    description: Description | None = None
    generation_profile_id: Profile | None = None
    answer_mode: Annotated[AnswerMode, Field(strict=False)] | None = None
    restore: bool | None = None

    @model_validator(mode="after")
    def check_restore(self) -> Self:
        if self.restore is not None and (
            not self.restore or self.model_fields_set - {"version", "restore"}
        ):
            raise ValueError("restore must be a separate operation")
        return self


class MemoryUpdate(VersionedUpdate):
    memory_capture_enabled: bool | None = None
    personalization_enabled: bool | None = None


class MemoryView(CamelModel):
    memory_capture_enabled: bool
    personalization_enabled: bool
    memory_settings_version: int
    settings_updated_at: datetime
    version: int


class CourseView(MemoryView):
    id: UUID
    title: str
    description: str
    answer_mode: AnswerMode
    generation_profile_id: UUID | None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime
