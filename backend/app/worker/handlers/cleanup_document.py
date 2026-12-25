"""Idempotent cleanup of archived document objects and orphaned upload objects."""

from __future__ import annotations

from uuid import UUID

from app.adapters.storage.objects import MinioDocumentObjects, ObjectStorageError
from app.domain.documents import object_key_matches
from app.domain.jobs import JobPermanentError, JobRetryableError
from app.repositories import documents as repo
from app.services.jobs import JobContext


def _parse_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def cleanup_document_handler(context: JobContext) -> None:
    claim = context.claim
    payload = claim.payload_json
    settings = context.service.settings
    objects = MinioDocumentObjects(settings)

    if claim.aggregate_type == "document":
        document_id = _parse_uuid(payload.get("document_id"))
        if document_id is None or document_id != claim.aggregate_id:
            raise JobPermanentError("CLEANUP_PAYLOAD_INVALID")
        with context.sessions() as db:
            keys = repo.version_object_keys(db, document_id)
    elif claim.aggregate_type == "document_version":
        if payload.get("reason") != "orphan":
            raise JobPermanentError("CLEANUP_PAYLOAD_INVALID")
        document_id = _parse_uuid(payload.get("document_id"))
        version_id = _parse_uuid(payload.get("version_id"))
        key = payload.get("object_key")
        if (
            document_id is None
            or version_id is None
            or claim.course_id is None
            or version_id != claim.aggregate_id
            or not object_key_matches(
                key,
                owner_id=claim.owner_id,
                course_id=claim.course_id,
                document_id=document_id,
                version_id=version_id,
            )
        ):
            raise JobPermanentError("CLEANUP_PAYLOAD_INVALID")
        keys = [key]
    else:
        raise JobPermanentError("CLEANUP_PAYLOAD_INVALID")

    try:
        for key in keys:
            objects.delete(key)
    except ObjectStorageError:
        raise JobRetryableError("CLEANUP_FAILED") from None
    context.commit()
