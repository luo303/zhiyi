"""Document upload, immutable version lifecycle and short-lived source links (F05)."""

from __future__ import annotations

import json
import logging
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from uuid import UUID, uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.adapters.storage.objects import (
    MinioDocumentObjects,
    ObjectStorageError,
    StagedUpload,
    UploadTooLarge,
    stage_file,
)
from app.core.config import Settings
from app.core.errors import ApiError
from app.core.time import utc_now
from app.domain.common import CursorError, decode_cursor, encode_cursor
from app.domain.documents import (
    DocumentRuleError,
    DocumentVersionState,
    build_object_key,
    classify_upload,
    validate_document_signature,
    validate_file_count,
)
from app.repositories import documents as repo
from app.schemas.common import CursorPage, DocumentContext
from app.schemas.documents import (
    DocumentContentLink,
    DocumentDeleteResult,
    DocumentRetryResult,
    DocumentUploadEntry,
    DocumentUploadResult,
    DocumentVersionSummary,
    DocumentView,
)
from app.schemas.jobs import NewJobTask, NewOutboxEvent
from app.services.idempotency import (
    IdempotencyDecision,
    IdempotencyKind,
    IdempotencyService,
    Operation,
)
from app.services.jobs import JobService

logger = logging.getLogger("zhiyi.documents")

_RULE_ERRORS: dict[str, tuple[int, str]] = {
    "UNSUPPORTED_MEDIA_TYPE": (415, "不支持的文件类型。"),
    "INVALID_FILE_SIGNATURE": (422, "文件内容与声明格式不符。"),
    "EMPTY_DOCUMENT": (422, "文件内容为空。"),
    "ENCRYPTED_DOCUMENT": (422, "暂不支持加密文档。"),
    "TOO_MANY_FILES": (422, "单批上传文件数量超过限制。"),
    "NO_TEXT_LAYER": (422, "文档没有可提取的文本。"),
    "INGESTION_FAILED": (422, "文档处理失败。"),
    "VALIDATION_ERROR": (422, "请求格式或字段不符合要求。"),
}
_DOWNLOADABLE_STATES = frozenset(
    {
        DocumentVersionState.ACTIVE,
        DocumentVersionState.ARCHIVED,
        DocumentVersionState.RETIRING,
    }
)


def _not_found() -> ApiError:
    return ApiError("RESOURCE_NOT_FOUND", "请求的资源不存在。", 404)


def _service_unavailable() -> ApiError:
    return ApiError("DEPENDENCY_UNAVAILABLE", "依赖服务暂不可用，请稍后重试。", 503)


@dataclass
class _PreparedUpload:
    staged: StagedUpload
    title: str
    extension: str
    media_type: str


@dataclass
class _PlannedFile:
    prepared: _PreparedUpload
    document_id: UUID
    version_id: UUID
    object_key: str | None
    title: str
    version_no: int
    duplicate_row: object | None = None


class DocumentService:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        objects: MinioDocumentObjects | None = None,
    ):
        self.sessions = sessions
        self.settings = settings
        self.objects = objects if objects is not None else MinioDocumentObjects(settings)
        self.jobs = JobService(sessions, settings)
        self.secret = settings.cursor_hmac_secret.get_secret_value().encode()
        self.embedding_profile = (
            f"{settings.embedding_provider}:{settings.embedding_model}:"
            f"{settings.embedding_dimensions}"
        )
        self.max_bytes = settings.document_max_bytes
        self.max_files = settings.document_max_files
        self.temp_dir = (
            Path(settings.document_temp_dir)
            if settings.document_temp_dir
            else Path(tempfile.gettempdir()) / "zhiyi-document-staging"
        )
        self.presign_seconds = settings.document_presign_seconds
        self.idempotency_ttl = settings.idempotency_pending_ttl_seconds
        # F06 fills these with stable parser/chunking profile identifiers; T05
        # versions store NULL and duplicate detection compares them null-safely.
        self.parser_profile: str | None = None
        self.chunking_profile: str | None = None

    # ------------------------------------------------------------------ helpers

    @staticmethod
    def _rule(error: DocumentRuleError) -> ApiError:
        status, message = _RULE_ERRORS.get(error.code, (422, "文件不符合要求。"))
        return ApiError(error.code, message, status)

    def _enqueue_ingest(
        self,
        db: Session,
        *,
        owner_id: UUID,
        course_id: UUID,
        document_id: UUID,
        version_id: UUID,
        generation: int,
        idempotency_key: str,
    ):
        payload = {
            "course_id": str(course_id),
            "publication_generation": generation,
            "document_id": str(document_id),
            "document_version_id": str(version_id),
        }
        event = NewOutboxEvent(
            owner_id=owner_id,
            course_id=course_id,
            event_type="DOCUMENT_INGEST_REQUESTED",
            aggregate_type="document_version",
            aggregate_id=version_id,
            generation=generation,
            payload=payload,
        )
        task = NewJobTask(
            owner_id=owner_id,
            course_id=course_id,
            task_type="ingest_document",
            aggregate_type="document_version",
            aggregate_id=version_id,
            idempotency_key=idempotency_key,
            payload=payload,
        )
        return self.jobs.enqueue(db, event, task)

    @staticmethod
    def _summary(row) -> DocumentVersionSummary:
        return DocumentVersionSummary(
            id=row["id"],
            document_id=row["document_id"],
            version_no=row["version_no"],
            status=DocumentVersionState(row["status"]),
            original_filename=row["original_filename"],
            media_type=row["media_type"],
            file_extension=row["file_extension"],
            size_bytes=row["size_bytes"],
            sha256=row["sha256"],
            embedding_profile=row["embedding_profile"],
            failure_code=row["failure_code"],
            created_at=row["created_at"],
            activated_at=row["activated_at"],
            archived_at=row["archived_at"],
        )

    def _view(self, db: Session, row) -> DocumentView:
        latest = repo.latest_version(db, row["id"])
        current = (
            repo.get_version(db, row["current_version_id"])
            if row["current_version_id"] is not None
            else None
        )
        return DocumentView(
            id=row["id"],
            course_id=row["course_id"],
            title=row["title"],
            status=DocumentVersionState(row["status"]),
            current_version_id=row["current_version_id"],
            version=row["version"],
            latest_version=self._summary(latest) if latest is not None else None,
            current_version=self._summary(current) if current is not None else None,
            chunk_count=0,
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    # ----------------------------------------------------------------- reading

    def get_document_context(
        self, owner_id: UUID, document_id: UUID, version_id: UUID | None = None
    ) -> DocumentContext:
        with self.sessions() as db:
            document = repo.get_document(db, owner_id, document_id)
            if document is None:
                raise _not_found()
            chosen = version_id if version_id is not None else document["current_version_id"]
            if chosen is None:
                raise ApiError("DOCUMENT_NOT_ACTIVE", "文档尚无可用版本。", 409)
            version = repo.get_version(db, chosen, document_id=document_id)
            if version is None:
                raise _not_found()
            if DocumentVersionState(version["status"]) not in _DOWNLOADABLE_STATES:
                raise ApiError(
                    "DOCUMENT_NOT_ACTIVE", "文档版本尚不可用于课程回答。", 409
                )
            return DocumentContext(
                owner_id=owner_id,
                course_id=document["course_id"],
                document_id=document_id,
                document_version_id=version["id"],
            )

    def get_document(self, owner_id: UUID, document_id: UUID) -> DocumentView:
        with self.sessions() as db:
            document = repo.get_document(db, owner_id, document_id)
            if document is None:
                raise _not_found()
            return self._view(db, document)

    def list_documents(
        self,
        owner_id: UUID,
        course_id: UUID,
        limit: int,
        cursor: str | None,
    ) -> CursorPage[DocumentView]:
        with self.sessions() as db:
            if repo.owned_course(db, owner_id, course_id) is None:
                raise _not_found()
            fingerprint = sha256(
                f"documents:{owner_id}:{course_id}".encode()
            ).hexdigest()
            before = None
            if cursor is not None:
                try:
                    payload = decode_cursor(cursor, fingerprint, self.secret)
                    (created,) = payload.sort_values
                    before = (datetime.fromisoformat(created), payload.id)
                except (CursorError, TypeError, ValueError):
                    raise ApiError(
                        "CURSOR_INVALID", "分页游标无效，请重新查询。", 422
                    ) from None
            rows = repo.list_documents_page(
                db, owner_id, course_id, limit + 1, before
            )
            items = [self._view(db, row) for row in rows[:limit]]
        more = len(rows) > limit
        next_cursor = None
        if more:
            next_cursor = encode_cursor(
                [items[-1].created_at], items[-1].id, fingerprint, self.secret
            )
        return CursorPage[DocumentView](
            items=items, has_more=more, next_cursor=next_cursor
        )

    def list_versions(
        self,
        owner_id: UUID,
        document_id: UUID,
        limit: int,
        cursor: str | None,
    ) -> CursorPage[DocumentVersionSummary]:
        with self.sessions() as db:
            if repo.get_document(db, owner_id, document_id) is None:
                raise _not_found()
            fingerprint = sha256(
                f"document_versions:{owner_id}:{document_id}".encode()
            ).hexdigest()
            before = None
            if cursor is not None:
                try:
                    payload = decode_cursor(cursor, fingerprint, self.secret)
                    (version_no,) = payload.sort_values
                    if not isinstance(version_no, int) or isinstance(version_no, bool):
                        raise ValueError("invalid version cursor")
                    before = (version_no, payload.id)
                except (CursorError, TypeError, ValueError):
                    raise ApiError(
                        "CURSOR_INVALID", "分页游标无效，请重新查询。", 422
                    ) from None
            rows = repo.list_versions_page(db, document_id, limit + 1, before)
            items = [self._summary(row) for row in rows[:limit]]
        more = len(rows) > limit
        next_cursor = None
        if more:
            next_cursor = encode_cursor(
                [items[-1].version_no], items[-1].id, fingerprint, self.secret
            )
        return CursorPage[DocumentVersionSummary](
            items=items, has_more=more, next_cursor=next_cursor
        )

    # ------------------------------------------------------------------ upload

    def upload(
        self,
        owner,
        course_id: UUID,
        uploads,
        replace_document_id: UUID | None,
        idempotency_key: str,
    ) -> DocumentUploadResult:
        owner_id = getattr(owner, "user_id", owner)
        files = list(uploads)
        try:
            validate_file_count(len(files), self.max_files)
        except DocumentRuleError as error:
            raise self._rule(error) from None
        if replace_document_id is not None and len(files) != 1:
            raise ApiError("VALIDATION_ERROR", "替换文档时只能上传一个文件。", 422)

        staged: list[_PreparedUpload] = []
        written: list[_PlannedFile] = []
        decision: IdempotencyDecision | None = None
        plans: list[_PlannedFile] = []
        try:
            with self.sessions() as db:
                if repo.owned_course(db, owner_id, course_id) is None:
                    raise _not_found()
                if replace_document_id is not None:
                    target = repo.get_document(db, owner_id, replace_document_id)
                    if target is None or target["course_id"] != course_id:
                        raise _not_found()

            for upload in files:
                try:
                    title, extension, media_type = classify_upload(
                        upload.filename, upload.content_type
                    )
                except DocumentRuleError as error:
                    raise self._rule(error) from None
                try:
                    staged_file = stage_file(
                        upload.file,
                        temp_dir=self.temp_dir,
                        max_bytes=self.max_bytes,
                    )
                except UploadTooLarge:
                    raise ApiError("FILE_TOO_LARGE", "文件超过大小限制。", 413) from None
                prepared = _PreparedUpload(staged_file, title, extension, media_type)
                staged.append(prepared)
                try:
                    validate_document_signature(staged_file.path, extension)
                except DocumentRuleError as error:
                    raise self._rule(error) from None

            request_body = json.dumps(
                {
                    "operation": "upload",
                    "course_id": str(course_id),
                    "replace_document_id": (
                        str(replace_document_id)
                        if replace_document_id is not None
                        else None
                    ),
                    "files": [
                        {
                            "original_filename": item.title,
                            "file_extension": item.extension,
                            "media_type": item.media_type,
                            "size_bytes": item.staged.size_bytes,
                            "sha256": item.staged.sha256,
                        }
                        for item in staged
                    ],
                },
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")

            # Reservation, duplicate planning and the pending result snapshot share
            # one transaction: a failure here leaves neither rows nor a stuck key.
            try:
                with self.sessions.begin() as db:
                    records = IdempotencyService(
                        db, pending_ttl_seconds=self.idempotency_ttl
                    )
                    decision = records.begin(
                        owner_id,
                        Operation.DOCUMENT_MUTATION,
                        idempotency_key,
                        request_body,
                    )
                    if decision.kind is IdempotencyKind.REPLAY_TERMINAL:
                        return DocumentUploadResult.model_validate(
                            decision.result, strict=False
                        )
                    if decision.kind is IdempotencyKind.REPLAY_PENDING:
                        if decision.result is None:
                            raise ApiError(
                                "IDEMPOTENCY_CONFLICT",
                                "幂等请求正在处理中，请稍后重试。",
                                409,
                            )
                        return DocumentUploadResult.model_validate(
                            decision.result, strict=False
                        )
                    if repo.owned_course(db, owner_id, course_id) is None:
                        raise _not_found()
                    if replace_document_id is not None:
                        target = repo.get_document(db, owner_id, replace_document_id)
                        if target is None or target["course_id"] != course_id:
                            raise _not_found()
                    plans = self._plan(
                        db, owner_id, course_id, staged, replace_document_id
                    )
                    pending = DocumentUploadResult(
                        items=[self._entry_for_plan(plan) for plan in plans]
                    )
                    records.record_pending(
                        decision,
                        pending.model_dump(mode="json"),
                        aggregate_id=plans[0].document_id,
                    )
            except ApiError:
                raise
            except Exception:
                raise _service_unavailable() from None

            try:
                for plan in plans:
                    if plan.duplicate_row is not None:
                        continue
                    assert plan.object_key is not None
                    # Track before the write so failed puts are also compensated.
                    written.append(plan)
                    self.objects.put_file(
                        plan.object_key,
                        plan.prepared.staged.path,
                        sha256=plan.prepared.staged.sha256,
                        size_bytes=plan.prepared.staged.size_bytes,
                        media_type=plan.prepared.media_type,
                    )
            except ObjectStorageError:
                self._discard_written_objects(
                    owner_id, course_id, written, reason="object_write_failed"
                )
                self._release_reservation(decision)
                raise _service_unavailable() from None

            try:
                with self.sessions.begin() as db:
                    result = self._persist_upload(
                        db,
                        owner_id=owner_id,
                        course_id=course_id,
                        plans=plans,
                        replace_document_id=replace_document_id,
                        decision=decision,
                        now=utc_now(),
                    )
                return result
            except ApiError:
                self._discard_written_objects(
                    owner_id, course_id, written, reason="persist_rejected"
                )
                self._release_reservation(decision)
                raise
            except Exception:
                self._schedule_orphan_cleanup(owner_id, course_id, written)
                self._release_reservation(decision)
                raise _service_unavailable() from None
        finally:
            for item in staged:
                item.staged.cleanup()

    @staticmethod
    def _entry_for_plan(plan: _PlannedFile) -> DocumentUploadEntry:
        if plan.duplicate_row is not None:
            row = plan.duplicate_row
            return DocumentUploadEntry(
                document_id=row["document_id"],
                version_id=row["id"],
                title=row["document_title"],
                original_filename=row["original_filename"],
                status=DocumentVersionState(row["status"]),
                version_no=row["version_no"],
                size_bytes=row["size_bytes"],
                sha256=row["sha256"],
                duplicate=True,
            )
        return DocumentUploadEntry(
            document_id=plan.document_id,
            version_id=plan.version_id,
            title=plan.title,
            original_filename=plan.prepared.title,
            status=DocumentVersionState.QUEUED,
            version_no=plan.version_no,
            size_bytes=plan.prepared.staged.size_bytes,
            sha256=plan.prepared.staged.sha256,
            duplicate=False,
        )

    def _plan(
        self,
        db: Session,
        owner_id: UUID,
        course_id: UUID,
        staged: list[_PreparedUpload],
        replace_document_id: UUID | None,
    ) -> list[_PlannedFile]:
        plans: list[_PlannedFile] = []
        replacement_title: str | None = None
        next_version_no = 1
        if replace_document_id is not None:
            target = repo.get_document(db, owner_id, replace_document_id)
            if target is None or target["course_id"] != course_id:
                raise _not_found()
            replacement_title = target["title"]
            next_version_no = repo.max_version_no(db, replace_document_id) + 1

        seen: dict[str, _PlannedFile] = {}
        for item in staged:
            if replace_document_id is not None:
                assert replacement_title is not None
                version_id = uuid4()
                plans.append(
                    _PlannedFile(
                        prepared=item,
                        document_id=replace_document_id,
                        version_id=version_id,
                        object_key=build_object_key(
                            owner_id,
                            course_id,
                            replace_document_id,
                            version_id,
                            item.extension,
                        ),
                        title=replacement_title,
                        version_no=next_version_no,
                    )
                )
                continue

            cached = seen.get(item.staged.sha256)
            if cached is None:
                duplicate_row = repo.find_duplicate_version(
                    db,
                    owner_id=owner_id,
                    course_id=course_id,
                    sha256=item.staged.sha256,
                    parser_profile=self.parser_profile,
                    chunking_profile=self.chunking_profile,
                    embedding_profile=self.embedding_profile,
                )
                if duplicate_row is not None:
                    plan = _PlannedFile(
                        prepared=item,
                        document_id=duplicate_row["document_id"],
                        version_id=duplicate_row["id"],
                        object_key=None,
                        title=duplicate_row["document_title"],
                        version_no=duplicate_row["version_no"],
                        duplicate_row=duplicate_row,
                    )
                    plans.append(plan)
                    seen[item.staged.sha256] = plan
                    continue
            else:
                if cached.duplicate_row is not None:
                    duplicate_row = cached.duplicate_row
                else:
                    duplicate_row = {
                        "document_id": cached.document_id,
                        "id": cached.version_id,
                        "document_title": cached.title,
                        "original_filename": cached.prepared.title,
                        "status": "QUEUED",
                        "version_no": cached.version_no,
                        "size_bytes": cached.prepared.staged.size_bytes,
                        "sha256": cached.prepared.staged.sha256,
                    }
                plans.append(
                    _PlannedFile(
                        prepared=item,
                        document_id=cached.document_id,
                        version_id=cached.version_id,
                        object_key=None,
                        title=cached.title,
                        version_no=cached.version_no,
                        duplicate_row=duplicate_row,
                    )
                )
                continue

            document_id = uuid4()
            version_id = uuid4()
            plan = _PlannedFile(
                prepared=item,
                document_id=document_id,
                version_id=version_id,
                object_key=build_object_key(
                    owner_id, course_id, document_id, version_id, item.extension
                ),
                title=item.title,
                version_no=1,
            )
            plans.append(plan)
            seen[item.staged.sha256] = plan
        return plans

    def _persist_upload(
        self,
        db: Session,
        *,
        owner_id: UUID,
        course_id: UUID,
        plans: list[_PlannedFile],
        replace_document_id: UUID | None,
        decision: IdempotencyDecision,
        now: datetime,
    ) -> DocumentUploadResult:
        replacement_generation = None
        if replace_document_id is not None:
            replacement_document = repo.get_document(
                db, owner_id, replace_document_id, lock=True
            )
            if (
                replacement_document is None
                or replacement_document["course_id"] != course_id
            ):
                raise _not_found()
            if repo.has_unfinished_version(db, replace_document_id):
                raise ApiError("VERSION_CONFLICT", "该文档仍有待处理的版本。", 409)
            next_version_no = repo.max_version_no(db, replace_document_id) + 1
            planned = plans[0]
            if (
                len(plans) != 1
                or planned.duplicate_row is not None
                or planned.version_no != next_version_no
                or planned.title != replacement_document["title"]
            ):
                # Another request changed the document between snapshot and commit.
                raise ApiError("VERSION_CONFLICT", "文档状态已变化，请刷新。", 409)
            status = (
                replacement_document["status"]
                if replacement_document["current_version_id"] is not None
                else "QUEUED"
            )
            updated = repo.update_document_for_replacement(
                db,
                owner_id=owner_id,
                document_id=replace_document_id,
                status=status,
                now=now,
            )
            if updated is None:
                raise _not_found()
            replacement_generation = updated["publication_generation"]

        entries: list[DocumentUploadEntry] = []
        for plan in plans:
            entries.append(self._entry_for_plan(plan))
            if plan.duplicate_row is not None:
                continue
            prepared = plan.prepared
            assert plan.object_key is not None
            if replace_document_id is not None:
                assert replacement_generation is not None
                generation = replacement_generation
            else:
                generation = 1
                repo.insert_document(
                    db,
                    document_id=plan.document_id,
                    course_id=course_id,
                    owner_id=owner_id,
                    title=plan.title,
                    status="QUEUED",
                    publication_generation=1,
                    version=1,
                    now=now,
                )
            repo.insert_version(
                db,
                version_id=plan.version_id,
                document_id=plan.document_id,
                course_id=course_id,
                owner_id=owner_id,
                version_no=plan.version_no,
                object_key=plan.object_key,
                original_filename=prepared.title,
                sha256=prepared.staged.sha256,
                size_bytes=prepared.staged.size_bytes,
                media_type=prepared.media_type,
                file_extension=prepared.extension,
                embedding_profile=self.embedding_profile,
                status="QUEUED",
                created_at=now,
            )
            task = self._enqueue_ingest(
                db,
                owner_id=owner_id,
                course_id=course_id,
                document_id=plan.document_id,
                version_id=plan.version_id,
                generation=generation,
                idempotency_key=f"ingest:{plan.version_id.hex}",
            )
            repo.insert_version_event(
                db,
                event_id=uuid4(),
                document_version_id=plan.version_id,
                from_status=None,
                to_status="QUEUED",
                task_id=task.id,
                error_code=None,
                now=now,
            )
        result = DocumentUploadResult(items=entries)
        IdempotencyService(
            db, pending_ttl_seconds=self.idempotency_ttl
        ).complete(decision, result.model_dump(mode="json"))
        return result

    def _discard_written_objects(
        self,
        owner_id: UUID,
        course_id: UUID,
        written: list[_PlannedFile],
        *,
        reason: str,
    ) -> None:
        orphaned: list[_PlannedFile] = []
        for plan in written:
            if plan.object_key is None:
                continue
            try:
                self.objects.delete(plan.object_key)
            except Exception:
                logger.warning(
                    "artifact_cleanup_failed",
                    extra={
                        "context": {
                            "reason": reason,
                            "version_id": str(plan.version_id),
                        }
                    },
                )
                orphaned.append(plan)
        if orphaned:
            self._schedule_orphan_cleanup(owner_id, course_id, orphaned)

    def _release_reservation(self, decision: IdempotencyDecision | None) -> None:
        if decision is None:
            return
        try:
            with self.sessions.begin() as db:
                IdempotencyService(db).release(decision)
        except Exception:
            logger.warning(
                "idempotency_release_failed",
                extra={"context": {"record_id": str(decision.record_id)}},
            )

    def _schedule_orphan_cleanup(
        self,
        owner_id: UUID,
        course_id: UUID,
        written: list[_PlannedFile],
    ) -> None:
        for plan in written:
            if plan.object_key is None:
                continue
            try:
                with self.sessions.begin() as db:
                    payload = {
                        "reason": "orphan",
                        "object_key": plan.object_key,
                        "document_id": str(plan.document_id),
                        "version_id": str(plan.version_id),
                        "course_id": str(course_id),
                    }
                    event = NewOutboxEvent(
                        owner_id=owner_id,
                        course_id=course_id,
                        event_type="DOCUMENT_CLEANUP_REQUESTED",
                        aggregate_type="document_version",
                        aggregate_id=plan.version_id,
                        generation=1,
                        payload=payload,
                    )
                    task = NewJobTask(
                        owner_id=owner_id,
                        course_id=course_id,
                        task_type="cleanup_document",
                        aggregate_type="document_version",
                        aggregate_id=plan.version_id,
                        idempotency_key=f"orphan:{plan.version_id.hex}",
                        payload=payload,
                    )
                    self.jobs.enqueue(db, event, task)
            except Exception:
                logger.warning(
                    "orphan_cleanup_enqueue_failed",
                    extra={"context": {"version_id": str(plan.version_id)}},
                )

    # ------------------------------------------------------------------- retry

    def retry(
        self, owner_id: UUID, document_id: UUID, idempotency_key: str
    ) -> DocumentRetryResult:
        request_body = json.dumps(
            {"operation": "retry", "document_id": str(document_id)},
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        with self.sessions.begin() as db:
            records = IdempotencyService(
                db, pending_ttl_seconds=self.idempotency_ttl
            )
            decision = records.begin(
                owner_id, Operation.DOCUMENT_MUTATION, idempotency_key, request_body
            )
            if decision.kind is IdempotencyKind.REPLAY_TERMINAL:
                return DocumentRetryResult.model_validate(
                    decision.result, strict=False
                )
            if decision.kind is IdempotencyKind.REPLAY_PENDING:
                if decision.result is None:
                    raise ApiError(
                        "IDEMPOTENCY_CONFLICT",
                        "幂等请求正在处理中，请稍后重试。",
                        409,
                    )
                return DocumentRetryResult.model_validate(
                    decision.result, strict=False
                )
            document = repo.get_document(db, owner_id, document_id, lock=True)
            if document is None:
                raise _not_found()
            latest = repo.latest_version(db, document_id)
            if latest is None or latest["status"] != "FAILED":
                raise ApiError(
                    "VERSION_CONFLICT", "只有失败的文档版本可以重试。", 409
                )
            now = utc_now()
            reset = repo.reset_version_for_retry(
                db, owner_id=owner_id, version_id=latest["id"], now=now
            )
            if reset is None:
                raise ApiError(
                    "VERSION_CONFLICT", "只有失败的文档版本可以重试。", 409
                )
            status = (
                "ACTIVE" if document["current_version_id"] is not None else "QUEUED"
            )
            updated = repo.update_document_for_retry(
                db,
                owner_id=owner_id,
                document_id=document_id,
                status=status,
                now=now,
            )
            if updated is None:
                raise _not_found()
            generation = updated["publication_generation"]
            task = self._enqueue_ingest(
                db,
                owner_id=owner_id,
                course_id=document["course_id"],
                document_id=document_id,
                version_id=latest["id"],
                generation=generation,
                idempotency_key=f"retry:{latest['id'].hex}:{generation}",
            )
            repo.insert_version_event(
                db,
                event_id=uuid4(),
                document_version_id=latest["id"],
                from_status="FAILED",
                to_status="QUEUED",
                task_id=task.id,
                error_code=None,
                now=now,
            )
            result = DocumentRetryResult(
                document_id=document_id,
                version_id=latest["id"],
                status=DocumentVersionState.QUEUED,
                version_no=latest["version_no"],
            )
            records.complete(decision, result.model_dump(mode="json"))
            return result

    # ------------------------------------------------------------------ delete

    def delete_document(
        self, owner_id: UUID, document_id: UUID, expected_version: int
    ) -> DocumentDeleteResult:
        with self.sessions.begin() as db:
            document = repo.get_document(db, owner_id, document_id, lock=True)
            if document is None:
                raise _not_found()
            if document["version"] != expected_version:
                raise ApiError(
                    "RESOURCE_VERSION_CONFLICT", "文档状态已变化，请刷新。", 409
                )
            now = utc_now()
            archived = repo.archive_document(
                db,
                owner_id=owner_id,
                document_id=document_id,
                expected_version=expected_version,
                now=now,
            )
            if archived is None:
                raise ApiError(
                    "RESOURCE_VERSION_CONFLICT", "文档状态已变化，请刷新。", 409
                )
            versions = repo.archive_versions(db, document_id, now=now)
            for version in versions:
                repo.insert_version_event(
                    db,
                    event_id=uuid4(),
                    document_version_id=version["id"],
                    from_status=version["status"],
                    to_status="ARCHIVED",
                    task_id=None,
                    error_code=None,
                    now=now,
                )
            version_ids = [
                row["id"] for row in repo.document_versions(db, document_id)
            ]
            repo.cancel_ingest_tasks(db, version_ids, now=now)
            payload = {
                "reason": "document_delete",
                "document_id": str(document_id),
                "course_id": str(document["course_id"]),
            }
            event = NewOutboxEvent(
                owner_id=owner_id,
                course_id=document["course_id"],
                event_type="DOCUMENT_CLEANUP_REQUESTED",
                aggregate_type="document",
                aggregate_id=document_id,
                generation=archived["publication_generation"],
                payload=payload,
            )
            task = NewJobTask(
                owner_id=owner_id,
                course_id=document["course_id"],
                task_type="cleanup_document",
                aggregate_type="document",
                aggregate_id=document_id,
                idempotency_key=f"document-cleanup:{document_id.hex}",
                payload=payload,
            )
            self.jobs.enqueue(db, event, task)
            return DocumentDeleteResult(
                document_id=document_id,
                status=DocumentVersionState.ARCHIVED,
                deleted_at=archived["deleted_at"],
                cleanup="PENDING",
            )

    # ----------------------------------------------------------------- content

    def content_link(
        self, owner_id: UUID, document_id: UUID, version_id: UUID | None
    ) -> DocumentContentLink:
        with self.sessions() as db:
            document = repo.get_document(db, owner_id, document_id)
            if document is None:
                raise _not_found()
            if version_id is None:
                if document["current_version_id"] is None:
                    raise ApiError(
                        "DOCUMENT_NOT_ACTIVE", "文档尚无可下载的活动版本。", 409
                    )
                version = repo.get_version(
                    db,
                    document["current_version_id"],
                    document_id=document_id,
                )
                if version is None:
                    raise _not_found()
            else:
                version = repo.get_version(
                    db, version_id, document_id=document_id
                )
                if version is None:
                    raise _not_found()
            if (
                DocumentVersionState(version["status"])
                not in _DOWNLOADABLE_STATES
            ):
                raise ApiError(
                    "DOCUMENT_NOT_ACTIVE", "文档版本尚不可下载。", 409
                )
            object_key = version["object_key"]
            media_type = version["media_type"]
            extension = version["file_extension"]
            original_filename = version["original_filename"]
            chosen_id = version["id"]
        expires_at = utc_now() + timedelta(seconds=self.presign_seconds)
        try:
            url = self.objects.presigned_get(
                object_key,
                expires_seconds=self.presign_seconds,
                media_type=media_type,
                extension=extension,
            )
        except ObjectStorageError:
            raise _service_unavailable() from None
        return DocumentContentLink(
            version_id=chosen_id,
            url=url,
            expires_at=expires_at,
            media_type=media_type,
            original_filename=original_filename,
        )


__all__ = ["DocumentService"]
