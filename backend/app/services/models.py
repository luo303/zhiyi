"""BYOK model profile service: encryption, lifecycle, active credential loading."""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.adapters.network.egress import EgressError, normalize_provider_base_url
from app.adapters.security.credentials import (
    CredentialCipher,
    CredentialError,
    CredentialIdentity,
    DecryptedCredential,
    EncryptedCredential,
)
from app.core.config import Settings
from app.core.errors import ApiError
from app.core.time import utc_now
from app.domain.common import CursorError, decode_cursor, encode_cursor
from app.domain.models import (
    MODEL_ERROR_CODES,
    ModelProfile,
    ModelProfileStatus,
    ModelProfileUnavailable,
    ModelProtocol,
    ModelProviderError,
    ModelPurpose,
    model_profile_fingerprint,
    normalize_parameters,
)
from app.repositories import model_profiles as repo
from app.schemas.common import CursorPage
from app.schemas.models import (
    ModelCapabilities,
    ModelProfileCreate,
    ModelProfileUpdate,
    ModelProfileView,
    ModelTestRequest,
    ModelTestResult,
)

PROBE_PROMPT = "Reply with OK."
_USER_PURPOSES = frozenset({ModelPurpose.CHAT.value, ModelPurpose.LEARNING.value})
_CHAT_PROTOCOL = ModelProtocol.OPENAI_CHAT_COMPLETIONS.value


def _not_found() -> ApiError:
    return ApiError("RESOURCE_NOT_FOUND", "请求的资源不存在。", 404)


def _version_conflict() -> ApiError:
    return ApiError("RESOURCE_VERSION_CONFLICT", "模型配置已变化，请刷新。", 409)


class CapabilityProbe(Protocol):
    async def probe(
        self, request: "ProbeRequest", credential: DecryptedCredential
    ) -> Mapping[str, bool]: ...


@dataclass(frozen=True)
class ProbeRequest:
    purpose: str
    protocol: str
    base_url: str
    model_name: str
    parameters: Mapping[str, Any]
    prompt: str = PROBE_PROMPT


@dataclass(frozen=True)
class ActiveModelCredential:
    profile: ModelProfile
    credential: DecryptedCredential
    fingerprint: str

    @property
    def owner_id(self) -> UUID | None:
        return self.profile.owner_id

    @property
    def profile_id(self) -> UUID:
        return self.profile.id

    @property
    def version(self) -> int:
        return self.profile.version

    @property
    def purpose(self) -> str:
        return self.profile.purpose


def _mapping_json(value: Any) -> Mapping[str, Any]:
    if value is None:
        return {}
    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, Mapping) else {}
    return value if isinstance(value, Mapping) else {}


def _profile_from_row(row: Mapping[str, Any]) -> ModelProfile:
    return ModelProfile(
        id=row["id"],
        owner_id=row["owner_id"],
        purpose=str(row["purpose"]),
        display_name=str(row["display_name"]),
        protocol=str(row["protocol"]),
        base_url=str(row["base_url"]),
        model_name=str(row["model_name"]),
        parameters=_mapping_json(row["parameters_json"]),
        status=str(row["status"]),
        is_default=bool(row["is_default"]),
        capabilities=_mapping_json(row["capabilities_json"]),
        last_verified_at=row["last_verified_at"],
        last_error_code=row["last_error_code"],
        version=int(row["version"]),
        deleted_at=row["deleted_at"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


def _stored_capabilities(value: Any) -> ModelCapabilities:
    raw = _mapping_json(value)
    return ModelCapabilities(
        text=bool(raw.get("text", False)),
        streaming=bool(raw.get("streaming", False)),
        structured=bool(raw.get("structured", False)),
    )


def _probe_capabilities(value: Any) -> ModelCapabilities:
    if isinstance(value, ModelCapabilities):
        return value
    if not isinstance(value, Mapping):
        raise ModelProviderError("MODEL_INVALID_RESPONSE")
    if set(value) - {"text", "streaming", "structured"}:
        raise ModelProviderError("MODEL_INVALID_RESPONSE")
    normalized: dict[str, bool] = {}
    for key in ("text", "streaming", "structured"):
        item = value.get(key, False)
        if not isinstance(item, bool):
            raise ModelProviderError("MODEL_INVALID_RESPONSE")
        normalized[key] = item
    return ModelCapabilities(**normalized)


def _view(row: Mapping[str, Any], credential_configured: bool) -> ModelProfileView:
    profile = _profile_from_row(row)
    return ModelProfileView(
        id=profile.id,
        purpose=ModelPurpose(profile.purpose),
        display_name=profile.display_name,
        protocol=ModelProtocol(profile.protocol),
        base_url=profile.base_url,
        model_name=profile.model_name,
        parameters=normalize_parameters(profile.parameters),
        status=ModelProfileStatus(profile.status),
        is_default=profile.is_default,
        capabilities=_stored_capabilities(profile.capabilities),
        credential_configured=credential_configured,
        fingerprint=model_profile_fingerprint(profile),
        last_verified_at=profile.last_verified_at,
        last_error_code=profile.last_error_code,
        version=profile.version,
        created_at=profile.created_at,
        updated_at=profile.updated_at,
    )


def _ensure_active(row: Mapping[str, Any] | None, expected_version: int | None) -> None:
    if row is None or row["deleted_at"] is not None:
        raise ModelProfileUnavailable()
    if row["owner_id"] is None or str(row["purpose"]) not in _USER_PURPOSES:
        raise ModelProfileUnavailable()
    if expected_version is not None and int(row["version"]) != expected_version:
        raise ModelProfileUnavailable()
    if str(row["status"]) != ModelProfileStatus.AVAILABLE.value:
        raise ModelProfileUnavailable()


def verify_active_profile(
    db: Session, owner_id: UUID, profile_id: UUID, expected_version: int
) -> None:
    """Re-check ownership, status and version inside the caller's transaction."""
    row = repo.get_owned(db, owner_id, profile_id, lock=True)
    _ensure_active(row, expected_version)


def _probe_error_code(error: Exception) -> str:
    if isinstance(error, ModelProviderError):
        return error.code
    code = getattr(error, "code", None)
    if isinstance(code, str) and code in MODEL_ERROR_CODES:
        return code
    if isinstance(error, TimeoutError):
        return "MODEL_TIMEOUT"
    return "MODEL_UNAVAILABLE"


class ModelProfileService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        *,
        probe: CapabilityProbe | None = None,
    ) -> None:
        self.sessions = sessions
        self.settings = settings
        self.secret = settings.cursor_hmac_secret.get_secret_value().encode()
        master = settings.model_credential_master_key
        self._cipher = CredentialCipher(master) if master is not None else None
        self.probe = probe

    def _require_cipher(self) -> CredentialCipher:
        if self._cipher is None:
            raise ApiError("DEPENDENCY_UNAVAILABLE", "模型凭据服务暂不可用。", 503)
        return self._cipher

    def _normalize_url(self, raw_url: str) -> str:
        try:
            return normalize_provider_base_url(
                raw_url, self.settings.allow_private_model_endpoints
            )
        except EgressError:
            raise ApiError("VALIDATION_ERROR", "模型接口地址不符合安全要求。", 422) from None

    @staticmethod
    def _kind(purpose: Any, protocol: Any) -> tuple[str, str]:
        purpose_value = purpose.value if isinstance(purpose, ModelPurpose) else str(purpose)
        protocol_value = (
            protocol.value if isinstance(protocol, ModelProtocol) else str(protocol)
        )
        if purpose_value not in _USER_PURPOSES or protocol_value != _CHAT_PROTOCOL:
            raise ApiError("VALIDATION_ERROR", "模型配置类型不受支持。", 422)
        return purpose_value, protocol_value

    def get_owned(self, owner_id: UUID, profile_id: UUID) -> ModelProfileView:
        with self.sessions() as db:
            row = repo.get_owned(db, owner_id, profile_id)
            if row is None:
                raise _not_found()
            return _view(row, repo.has_credential(db, profile_id))

    def list_profiles(
        self, owner_id: UUID, limit: int = 20, cursor: str | None = None
    ) -> CursorPage[ModelProfileView]:
        fingerprint = sha256(f"model_profiles:{owner_id}".encode()).hexdigest()
        before: tuple[datetime, UUID] | None = None
        if cursor is not None:
            try:
                payload = decode_cursor(cursor, fingerprint, self.secret)
                (created,) = payload.sort_values
                before = (datetime.fromisoformat(created), payload.id)
            except (CursorError, TypeError, ValueError):
                raise ApiError("CURSOR_INVALID", "分页游标无效，请重新查询。", 422) from None
        with self.sessions() as db:
            rows = repo.list_owned(db, owner_id, limit + 1, before)
            visible = rows[:limit]
            configured = repo.configured_profile_ids(
                db, [row["id"] for row in visible]
            )
        items = [_view(row, row["id"] in configured) for row in visible]
        more = len(rows) > limit
        next_cursor = None
        if more:
            next_cursor = encode_cursor(
                [items[-1].created_at], items[-1].id, fingerprint, self.secret
            )
        return CursorPage[ModelProfileView](
            items=items, has_more=more, next_cursor=next_cursor
        )

    def create(self, owner_id: UUID, body: ModelProfileCreate) -> ModelProfileView:
        purpose, protocol = self._kind(body.purpose, body.protocol)
        if body.is_default and purpose != ModelPurpose.CHAT.value:
            raise ApiError("VALIDATION_ERROR", "只有对话模型可设为默认。", 422)
        base_url = self._normalize_url(body.base_url)
        parameters = normalize_parameters(body.parameters)
        cipher = self._require_cipher()
        profile_id = uuid4()
        now = utc_now()
        record = cipher.seal(
            owner_id=owner_id,
            profile_id=profile_id,
            purpose=purpose,
            key_version=1,
            secret=body.api_key,
        )
        try:
            with self.sessions.begin() as db:
                if body.is_default:
                    repo.clear_default_chat(db, owner_id, now=now)
                row = repo.insert_profile(
                    db,
                    profile_id=profile_id,
                    owner_id=owner_id,
                    purpose=purpose,
                    display_name=body.display_name,
                    protocol=protocol,
                    base_url=base_url,
                    model_name=body.model_name,
                    parameters=parameters,
                    is_default=body.is_default,
                    now=now,
                )
                repo.upsert_credential(db, profile_id, record, now=now)
                return _view(row, True)
        except IntegrityError:
            raise ApiError(
                "RESOURCE_VERSION_CONFLICT", "默认模型配置已变化，请刷新。", 409
            ) from None

    def replace(
        self, owner_id: UUID, profile_id: UUID, body: ModelProfileUpdate
    ) -> ModelProfileView:
        fields = body.model_fields_set - {"version"}
        if not fields:
            raise ApiError("VALIDATION_ERROR", "请提供需要更新的配置。", 422)
        changes: dict[str, Any] = {}
        reset_verification = False
        if "display_name" in fields:
            changes["display_name"] = body.display_name
        if "base_url" in fields:
            changes["base_url"] = self._normalize_url(body.base_url)
            reset_verification = True
        if "model_name" in fields:
            changes["model_name"] = body.model_name
            reset_verification = True
        if "parameters" in fields:
            changes["parameters"] = normalize_parameters(body.parameters)
            reset_verification = True
        if "api_key" in fields:
            reset_verification = True
        if "is_default" in fields:
            changes["is_default"] = body.is_default
        now = utc_now()
        credentials: tuple[EncryptedCredential, int] | None = None
        with self.sessions.begin() as db:
            row = repo.get_owned(db, owner_id, profile_id, lock=True)
            if row is None:
                raise _not_found()
            if int(row["version"]) != body.version:
                raise _version_conflict()
            if "is_default" in fields:
                if body.is_default and row["purpose"] != ModelPurpose.CHAT.value:
                    raise ApiError("VALIDATION_ERROR", "只有对话模型可设为默认。", 422)
                if body.is_default:
                    repo.clear_default_chat(
                        db, owner_id, now=now, exclude_id=profile_id
                    )
            if "api_key" in fields:
                cipher = self._require_cipher()
                existing = repo.get_credential(db, profile_id)
                key_version = int(existing["key_version"]) if existing else 1
                sealed = cipher.seal(
                    owner_id=owner_id,
                    profile_id=profile_id,
                    purpose=str(row["purpose"]),
                    key_version=key_version,
                    secret=body.api_key,
                )
                credentials = (sealed, key_version)
            if reset_verification:
                changes.update(
                    status=ModelProfileStatus.UNVERIFIED.value,
                    capabilities={},
                    last_verified_at=None,
                    last_error_code=None,
                )
            updated = repo.update_profile(
                db, owner_id, profile_id, body.version, changes, now=now
            )
            if updated is None:
                raise _version_conflict()
            if credentials is not None:
                repo.upsert_credential(db, profile_id, credentials[0], now=now)
            return _view(updated, repo.has_credential(db, profile_id))

    def delete(self, owner_id: UUID, profile_id: UUID, version: int) -> None:
        with self.sessions.begin() as db:
            row = repo.get_owned(db, owner_id, profile_id, lock=True)
            if row is None:
                raise _not_found()
            if int(row["version"]) != version:
                raise _version_conflict()
            deleted = repo.soft_delete_profile(
                db, owner_id, profile_id, version, now=utc_now()
            )
            if deleted is None:
                raise _version_conflict()

    def load_active_credential(
        self, owner_id: UUID, profile_id: UUID, expected_version: int | None = None
    ) -> ActiveModelCredential:
        return load_active_credential(self, owner_id, profile_id, expected_version)

    async def test_unsaved(
        self, owner_id: UUID, body: ModelTestRequest
    ) -> ModelTestResult:
        purpose, protocol = self._kind(body.purpose, body.protocol)
        base_url = self._normalize_url(body.base_url)
        parameters = normalize_parameters(body.parameters)
        now = utc_now()
        profile = ModelProfile(
            id=UUID(int=0),
            owner_id=owner_id,
            purpose=purpose,
            display_name="",
            protocol=protocol,
            base_url=base_url,
            model_name=body.model_name,
            parameters=parameters,
            status=ModelProfileStatus.UNVERIFIED.value,
            is_default=False,
            capabilities={},
            last_verified_at=None,
            last_error_code=None,
            version=1,
            deleted_at=None,
            created_at=now,
            updated_at=now,
        )
        fingerprint = model_profile_fingerprint(profile)
        identity = CredentialIdentity(owner_id, profile.id, purpose, 1)
        credential = DecryptedCredential(body.api_key.get_secret_value(), identity)
        request = ProbeRequest(
            purpose=purpose,
            protocol=protocol,
            base_url=base_url,
            model_name=body.model_name,
            parameters=parameters,
            prompt=PROBE_PROMPT,
        )
        status = ModelProfileStatus.AVAILABLE
        capabilities = ModelCapabilities()
        verified_at: datetime | None = None
        error_code: str | None = None
        try:
            if self.probe is None:
                raise ModelProviderError("MODEL_UNAVAILABLE")
            capabilities = _probe_capabilities(
                await self.probe.probe(request, credential)
            )
            verified_at = utc_now()
        except Exception as error:
            status = ModelProfileStatus.FAILED
            capabilities = ModelCapabilities()
            error_code = _probe_error_code(error)
        return ModelTestResult(
            status=status,
            capabilities=capabilities,
            fingerprint=fingerprint,
            last_verified_at=verified_at,
            last_error_code=error_code,
        )

    async def test_saved(self, owner_id: UUID, profile_id: UUID) -> ModelTestResult:
        with self.sessions() as db:
            row = repo.get_owned(db, owner_id, profile_id)
            if row is None:
                raise _not_found()
            credential_row = repo.get_credential(db, profile_id)
            if credential_row is None:
                raise _not_found()
        profile = _profile_from_row(row)
        fingerprint = model_profile_fingerprint(profile)
        request = ProbeRequest(
            purpose=profile.purpose,
            protocol=profile.protocol,
            base_url=profile.base_url,
            model_name=profile.model_name,
            parameters=normalize_parameters(profile.parameters),
            prompt=PROBE_PROMPT,
        )
        status = ModelProfileStatus.AVAILABLE
        capabilities = ModelCapabilities()
        verified_at: datetime | None = None
        error_code: str | None = None
        try:
            cipher = self._cipher
            if cipher is None:
                raise ModelProviderError("MODEL_UNAVAILABLE")
            credential = cipher.open(
                EncryptedCredential(
                    wrapped_dek=bytes(credential_row["wrapped_dek"]),
                    encrypted_secret=bytes(credential_row["encrypted_secret"]),
                    wrap_nonce=bytes(credential_row["wrap_nonce"]),
                    secret_nonce=bytes(credential_row["secret_nonce"]),
                    key_version=int(credential_row["key_version"]),
                ),
                CredentialIdentity(
                    owner_id,
                    profile_id,
                    profile.purpose,
                    int(credential_row["key_version"]),
                ),
            )
            if self.probe is None:
                raise ModelProviderError("MODEL_UNAVAILABLE")
            capabilities = _probe_capabilities(
                await self.probe.probe(request, credential)
            )
            verified_at = utc_now()
        except (CredentialError, ValueError):
            status = ModelProfileStatus.FAILED
            capabilities = ModelCapabilities()
            error_code = "MODEL_UNAVAILABLE"
        except Exception as error:
            status = ModelProfileStatus.FAILED
            capabilities = ModelCapabilities()
            error_code = _probe_error_code(error)
        with self.sessions.begin() as db:
            current = repo.get_owned(db, owner_id, profile_id, lock=True)
            if current is None:
                raise _not_found()
            if int(current["version"]) != profile.version:
                raise _version_conflict()
            now = utc_now()
            changes = {
                "status": status.value,
                "capabilities": capabilities.model_dump(),
                "last_verified_at": (
                    verified_at if verified_at is not None else current["last_verified_at"]
                ),
                "last_error_code": error_code,
            }
            updated = repo.update_profile(
                db, owner_id, profile_id, profile.version, changes, now=now
            )
            if updated is None:
                raise _version_conflict()
            return ModelTestResult(
                status=ModelProfileStatus(str(updated["status"])),
                capabilities=_stored_capabilities(updated["capabilities_json"]),
                fingerprint=model_profile_fingerprint(_profile_from_row(updated)),
                last_verified_at=updated["last_verified_at"],
                last_error_code=updated["last_error_code"],
            )


def load_active_credential(
    service: ModelProfileService,
    owner_id: UUID,
    profile_id: UUID,
    expected_version: int | None = None,
) -> ActiveModelCredential:
    with service.sessions() as db:
        row = repo.get_owned(db, owner_id, profile_id)
        _ensure_active(row, expected_version)
        credential_row = repo.get_credential(db, profile_id)
        if credential_row is None:
            raise ModelProfileUnavailable()
    cipher = service._cipher
    if cipher is None:
        raise ModelProfileUnavailable()
    try:
        credential = cipher.open(
            EncryptedCredential(
                wrapped_dek=bytes(credential_row["wrapped_dek"]),
                encrypted_secret=bytes(credential_row["encrypted_secret"]),
                wrap_nonce=bytes(credential_row["wrap_nonce"]),
                secret_nonce=bytes(credential_row["secret_nonce"]),
                key_version=int(credential_row["key_version"]),
            ),
            CredentialIdentity(
                owner_id,
                profile_id,
                str(row["purpose"]),
                int(credential_row["key_version"]),
            ),
        )
    except CredentialError:
        raise ModelProfileUnavailable() from None
    profile = _profile_from_row(row)
    return ActiveModelCredential(
        profile=profile,
        credential=credential,
        fingerprint=model_profile_fingerprint(profile),
    )
