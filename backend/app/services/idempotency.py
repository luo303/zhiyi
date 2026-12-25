import json
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.errors import ApiError


class Operation(StrEnum):
    COURSE_CREATE = "COURSE_CREATE"
    DOCUMENT_MUTATION = "DOCUMENT_MUTATION"


@dataclass(frozen=True)
class IdempotencyDecision:
    record_id: UUID
    aggregate_id: UUID
    result: dict | None = None


class IdempotencyService:
    """Reservation and completion share the caller's business transaction."""

    def __init__(self, db: Session):
        self.db = db

    def begin(
        self, owner_id: UUID, operation: str, key: str, request_body: bytes
    ) -> IdempotencyDecision:
        if not 1 <= len(key) <= 128 or not key.strip():
            raise ApiError("VALIDATION_ERROR", "幂等键格式错误。", 422)
        canonical = json.dumps(
            json.loads(request_body), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        fingerprint = sha256(canonical.encode()).hexdigest()
        scope = dict(owner=owner_id, operation=Operation(operation).value, key=key)
        decision = IdempotencyDecision(uuid4(), uuid4())
        # At READ COMMITTED a competing insert waits for the winner to commit or roll back.
        inserted = self.db.scalar(
            text("""
            INSERT INTO idempotency_records
                (id, owner_id, operation, idempotency_key, request_hash, aggregate_id, status)
            VALUES (:id, :owner, :operation, :key, :hash, :aggregate, 'PENDING')
            ON CONFLICT ON CONSTRAINT uq_idempotency_scope DO NOTHING RETURNING id
        """),
            dict(scope, id=decision.record_id, hash=fingerprint, aggregate=decision.aggregate_id),
        )
        if inserted:
            return decision
        row = (
            self.db.execute(
                text("""
            SELECT id, request_hash, aggregate_id, result_ref FROM idempotency_records
            WHERE owner_id=:owner AND operation=:operation AND idempotency_key=:key
        """),
                scope,
            )
            .mappings()
            .one()
        )
        if row.request_hash != fingerprint or row.result_ref is None:
            raise ApiError("IDEMPOTENCY_CONFLICT", "幂等键已用于其他请求或请求处理中。", 409)
        return IdempotencyDecision(row.id, row.aggregate_id, row.result_ref)

    def complete(self, decision: IdempotencyDecision, result: dict):
        self.db.execute(
            text("""
            UPDATE idempotency_records SET status='COMPLETED',
                result_ref=CAST(:result AS jsonb), updated_at=now()
            WHERE id=:id AND status='PENDING' RETURNING id
        """),
            dict(id=decision.record_id, result=json.dumps(result)),
        ).one()
