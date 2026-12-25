import json
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from uuid import UUID, uuid4

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.errors import ApiError

DEFAULT_PENDING_TTL_SECONDS = 300


class Operation(StrEnum):
    COURSE_CREATE = "COURSE_CREATE"
    DOCUMENT_MUTATION = "DOCUMENT_MUTATION"


class IdempotencyKind(StrEnum):
    NEW = "NEW"
    REPLAY_PENDING = "REPLAY_PENDING"
    REPLAY_TERMINAL = "REPLAY_TERMINAL"


@dataclass(frozen=True)
class IdempotencyDecision:
    record_id: UUID
    aggregate_id: UUID
    attempt_token: UUID
    kind: IdempotencyKind = IdempotencyKind.NEW
    result: dict | None = None


class IdempotencyService:
    """Owner-scoped idempotency records.

    Pending reservations carry a stored result snapshot for ``REPLAY_PENDING`` and an
    ``attempt_token`` so a stale pending record can be taken over after TTL without
    letting the abandoned request complete or release the new owner's reservation.
    """

    def __init__(
        self, db: Session, *, pending_ttl_seconds: int = DEFAULT_PENDING_TTL_SECONDS
    ):
        self.db = db
        self.pending_ttl_seconds = pending_ttl_seconds

    @staticmethod
    def _scope(
        owner_id: UUID, operation: str, key: str, request_body: bytes
    ) -> tuple[dict, str]:
        if not 1 <= len(key) <= 128 or not key.strip():
            raise ApiError("VALIDATION_ERROR", "幂等键格式错误。", 422)
        canonical = json.dumps(
            json.loads(request_body), sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        fingerprint = sha256(canonical.encode()).hexdigest()
        scope = {"owner": owner_id, "operation": Operation(operation).value, "key": key}
        return scope, fingerprint

    def _select_record(self, scope: dict):
        return (
            self.db.execute(
                text("""
            SELECT id, request_hash, aggregate_id, status, result_ref, attempt_token,
                   updated_at <= now() - CAST(:ttl AS integer) * interval '1 second' AS stale
            FROM idempotency_records
            WHERE owner_id=:owner AND operation=:operation AND idempotency_key=:key
        """),
                dict(scope, ttl=self.pending_ttl_seconds),
            )
            .mappings()
            .one()
        )

    def begin(
        self, owner_id: UUID, operation: str, key: str, request_body: bytes
    ) -> IdempotencyDecision:
        scope, fingerprint = self._scope(owner_id, operation, key, request_body)
        token = uuid4()
        aggregate = uuid4()
        record_id = uuid4()
        # At READ COMMITTED a competing insert waits for the winner to commit or roll back.
        inserted = self.db.scalar(
            text("""
            INSERT INTO idempotency_records
                (id, owner_id, operation, idempotency_key, request_hash, aggregate_id,
                 status, attempt_token)
            VALUES (:id, :owner, :operation, :key, :hash, :aggregate, 'PENDING', :token)
            ON CONFLICT ON CONSTRAINT uq_idempotency_scope DO NOTHING RETURNING id
        """),
            {
                **scope,
                "id": record_id,
                "hash": fingerprint,
                "aggregate": aggregate,
                "token": token,
            },
        )
        if inserted:
            return IdempotencyDecision(record_id, aggregate, token)

        for _ in range(3):
            row = self._select_record(scope)
            if row.request_hash != fingerprint:
                raise ApiError(
                    "IDEMPOTENCY_CONFLICT", "幂等键已用于其他请求。", 409
                )
            if row.status == "COMPLETED":
                return IdempotencyDecision(
                    row.id,
                    row.aggregate_id,
                    row.attempt_token or uuid4(),
                    IdempotencyKind.REPLAY_TERMINAL,
                    row.result_ref,
                )
            if row.status != "PENDING":
                raise ApiError(
                    "IDEMPOTENCY_CONFLICT", "幂等键状态不可重放。", 409
                )
            if row.result_ref is not None and not row.stale:
                return IdempotencyDecision(
                    row.id,
                    row.aggregate_id,
                    row.attempt_token or uuid4(),
                    IdempotencyKind.REPLAY_PENDING,
                    row.result_ref,
                )
            # Legacy pending rows without a snapshot (old T02/T05 behaviour) or
            # expired pending requests may be taken over with a fresh attempt token.
            new_token, new_aggregate = uuid4(), uuid4()
            taken = self.db.scalar(
                text("""
                    UPDATE idempotency_records
                    SET aggregate_id=:aggregate,
                        attempt_token=:token,
                        result_ref=NULL,
                        updated_at=now()
                    WHERE id=:id
                      AND status='PENDING'
                      AND (
                        result_ref IS NULL
                        OR updated_at <= now() - CAST(:ttl AS integer) * interval '1 second'
                      )
                    RETURNING id
                """),
                {
                    "id": row.id,
                    "aggregate": new_aggregate,
                    "token": new_token,
                    "ttl": self.pending_ttl_seconds,
                },
            )
            if taken:
                return IdempotencyDecision(row.id, new_aggregate, new_token)
        raise ApiError(
            "IDEMPOTENCY_CONFLICT", "幂等请求正在处理中，请稍后重试。", 409
        )

    def record_pending(
        self,
        decision: IdempotencyDecision,
        result: dict,
        *,
        aggregate_id: UUID | None = None,
    ) -> None:
        """Persist the planned result of a pending request for REPLAY_PENDING."""
        updated = self.db.scalar(
            text("""
                UPDATE idempotency_records
                SET result_ref=CAST(:result AS jsonb),
                    aggregate_id=COALESCE(CAST(:aggregate AS uuid), aggregate_id),
                    updated_at=now()
                WHERE id=:id AND status='PENDING' AND attempt_token=:token
                RETURNING id
            """),
            {
                "id": decision.record_id,
                "token": decision.attempt_token,
                "result": json.dumps(result),
                "aggregate": aggregate_id,
            },
        )
        if updated is None:
            raise ApiError(
                "IDEMPOTENCY_CONFLICT", "幂等请求已过期或被接管，请重试。", 409
            )

    def complete(self, decision: IdempotencyDecision, result: dict) -> None:
        updated = self.db.scalar(
            text("""
            UPDATE idempotency_records SET status='COMPLETED',
                result_ref=CAST(:result AS jsonb), updated_at=now()
            WHERE id=:id AND status='PENDING' AND attempt_token=:token
            RETURNING id
        """),
            {
                "id": decision.record_id,
                "token": decision.attempt_token,
                "result": json.dumps(result),
            },
        )
        if updated is None:
            raise ApiError(
                "IDEMPOTENCY_CONFLICT", "幂等请求已过期或被接管，请重试。", 409
            )

    def release(self, decision: IdempotencyDecision) -> bool:
        """Drop this attempt's pending reservation; completed records are immutable."""
        deleted = self.db.scalar(
            text("""
                DELETE FROM idempotency_records
                WHERE id=:id AND status='PENDING' AND attempt_token=:token
                RETURNING id
            """),
            {"id": decision.record_id, "token": decision.attempt_token},
        )
        return deleted is not None
