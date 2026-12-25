from datetime import datetime
from hashlib import sha256
from uuid import UUID

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.core.errors import ApiError
from app.core.time import utc_now
from app.domain.common import CursorError, decode_cursor, encode_cursor
from app.repositories import courses as repo
from app.repositories import model_profiles as profile_repo
from app.schemas.common import CourseContext, CursorPage
from app.schemas.courses import CourseCreate, CourseUpdate, CourseView, MemoryUpdate
from app.schemas.enums import AnswerMode
from app.services.idempotency import IdempotencyService, Operation


def _not_found():
    return ApiError("RESOURCE_NOT_FOUND", "请求的资源不存在。", 404)


def _view(row) -> CourseView:
    values = {key: row[key] for key in CourseView.model_fields}
    values["answer_mode"] = AnswerMode(values["answer_mode"])
    return CourseView(**values)


def _check_profile(db, owner_id: UUID, profile_id: UUID | None):
    if profile_id is None:
        return
    row = profile_repo.get_owned(db, owner_id, profile_id)
    if row is None or row["purpose"] != "chat":
        raise _not_found()


class CourseService:
    def __init__(self, sessions: sessionmaker[Session], settings: Settings):
        self.sessions = sessions
        self.secret = settings.cursor_hmac_secret.get_secret_value().encode()
        self.profile = f"{settings.embedding_provider}:{settings.embedding_model}:{settings.embedding_dimensions}"

    @staticmethod
    def _owned(db, user_id, course_id, include_archived=False, lock=False):
        row = repo.owned(db, user_id, course_id, include_archived, lock)
        if row is None:
            raise _not_found()
        context = CourseContext(
            owner_id=row.owner_id, course_id=row.id, embedding_profile=row.embedding_profile
        )
        return context, row

    def get_owned_course(
        self, user_id: UUID, course_id: UUID, include_archived: bool = False
    ) -> CourseContext:
        with self.sessions() as db:
            context, _ = self._owned(db, user_id, course_id, include_archived)
            return context

    def read(self, owner: UUID, course: UUID) -> CourseView:
        with self.sessions() as db:
            _, row = self._owned(db, owner, course)
            return _view(row)

    def list_courses(self, owner: UUID, include_archived: bool, limit: int, cursor: str | None):
        fingerprint = sha256(f"courses:{owner}:{include_archived}".encode()).hexdigest()
        before = None
        if cursor is not None:
            try:
                payload = decode_cursor(cursor, fingerprint, self.secret)
                (created,) = payload.sort_values
                before = (datetime.fromisoformat(created), payload.id)
            except (CursorError, TypeError, ValueError):
                raise ApiError("CURSOR_INVALID", "分页游标无效，请重新查询。", 422) from None
        with self.sessions() as db:
            rows = repo.page(db, owner, include_archived, limit + 1, before)
        items = [_view(row) for row in rows[:limit]]
        more = len(rows) > limit
        next_cursor = None
        if more:
            next_cursor = encode_cursor(
                [items[-1].created_at], items[-1].id, fingerprint, self.secret
            )
        return CursorPage[CourseView](items=items, has_more=more, next_cursor=next_cursor)

    def create(self, owner: UUID, body: CourseCreate, key: str) -> CourseView:
        with self.sessions.begin() as db:
            _check_profile(db, owner, body.generation_profile_id)
            records = IdempotencyService(db)
            decision = records.begin(
                owner, Operation.COURSE_CREATE, key, body.model_dump_json().encode()
            )
            if decision.result is not None:
                return CourseView.model_validate(decision.result, strict=False)
            course = _view(
                repo.create(
                    db,
                    owner,
                    decision.aggregate_id,
                    body.title,
                    body.description,
                    self.profile,
                    generation_profile_id=body.generation_profile_id,
                )
            )
            records.complete(decision, course.model_dump(mode="json"))
            return course

    def update(
        self, owner: UUID, course: UUID, version: int, body: CourseUpdate | MemoryUpdate | None
    ):
        # DELETE supplies no patch. Only an explicit restore may lock an archived row.
        restore = isinstance(body, CourseUpdate) and body.restore is True
        with self.sessions.begin() as db:
            ctx, row = self._owned(db, owner, course, include_archived=restore, lock=True)
            if row.version != version or (restore and row.archived_at is None):
                raise ApiError("RESOURCE_VERSION_CONFLICT", "课程状态已变化，请刷新。", 409)
            if body is None:
                changes = {"archived_at": utc_now()}
            elif restore:
                changes = {"archived_at": None}
            else:
                changes = body.model_dump(exclude_unset=True, exclude={"version", "restore"})
                _check_profile(db, owner, changes.get("generation_profile_id"))
                if "answer_mode" in changes:
                    changes["answer_mode"] = changes["answer_mode"].value
            memory_changed = isinstance(body, MemoryUpdate) and any(
                row[key] != value for key, value in changes.items()
            )
            return _view(
                repo.update(db, ctx.owner_id, ctx.course_id, version, changes, memory_changed)
            )
