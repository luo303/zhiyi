"""Deferred ingest handler: keeps queued ingest tasks pending until F06 parsing lands.

F05 creates ``ingest_document`` tasks and versions in ``QUEUED``. Registering the
task type here prevents the Worker from terminal-failing uploads as
``UNREGISTERED_TASK_TYPE`` before F06 provides the real parsing/indexing handler.
"""

from __future__ import annotations

from uuid import UUID

from app.domain.jobs import JobPermanentError, LeaseLostError
from app.services.jobs import JobContext

# Re-check interval for deferred ingest tasks; F06 replaces this handler with the
# real parser and can reuse the same claim/defer contract if work is not ready.
DEFER_DELAY_SECONDS = 60


def _parse_uuid(value: object) -> UUID | None:
    if not isinstance(value, str):
        return None
    try:
        return UUID(value)
    except ValueError:
        return None


def ingest_document_handler(context: JobContext) -> None:
    """Validate the ingest payload, then release the task without consuming an attempt."""
    claim = context.claim
    payload = claim.payload_json
    document_id = _parse_uuid(payload.get("document_id"))
    version_id = _parse_uuid(payload.get("document_version_id"))
    course_id = _parse_uuid(payload.get("course_id"))
    generation = payload.get("publication_generation")
    if (
        claim.aggregate_type != "document_version"
        or document_id is None
        or version_id is None
        or course_id is None
        or version_id != claim.aggregate_id
        or claim.course_id is None
        or course_id != claim.course_id
        or isinstance(generation, bool)
        or not isinstance(generation, int)
        or generation < 1
    ):
        raise JobPermanentError("INGEST_PAYLOAD_INVALID")
    if not context.service.defer(claim, DEFER_DELAY_SECONDS):
        raise LeaseLostError("task lease is no longer owned")
