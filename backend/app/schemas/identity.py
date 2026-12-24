from datetime import datetime
from uuid import UUID

from pydantic import Field, field_validator

from app.domain.identity import normalize_email, validate_password
from app.schemas.common import CamelModel


class CredentialsRequest(CamelModel):
    email: str = Field(max_length=320)
    password: str = Field(
        min_length=12, max_length=128, repr=False, json_schema_extra={"writeOnly": True}
    )

    _normalize = field_validator("email")(normalize_email)
    _password = field_validator("password")(validate_password)


class SessionInfo(CamelModel):
    user_id: UUID
    email: str
    expires_at: datetime


class SessionView(SessionInfo):
    csrf_token: str = Field(repr=False)
