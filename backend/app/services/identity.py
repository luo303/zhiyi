from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from secrets import token_urlsafe
from threading import BoundedSemaphore, Lock
from time import monotonic

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from argon2.low_level import Type
from sqlalchemy.orm import Session, sessionmaker

from app.core.errors import ApiError
from app.core.time import utc_now
from app.repositories import identity as repo
from app.schemas.identity import CredentialsRequest, SessionInfo

_hasher = PasswordHasher(type=Type.ID)
_dummy = _hasher.hash(token_urlsafe(32))
_hash_slots = BoundedSemaphore(4)


def digest(value: str) -> str:
    return sha256(value.encode()).hexdigest()


class LoginLimits:
    """Fixed windows per process. Reject new keys at capacity instead of evicting live limits."""

    def __init__(self):
        self.lock = Lock()
        self.windows: OrderedDict[str, tuple[float, int]] = OrderedDict()

    def check(self, ip: str, email: str):
        with self.lock:
            now = monotonic()
            while self.windows and next(iter(self.windows.values()))[0] <= now:
                self.windows.popitem(last=False)
            for key, maximum in (("ip:" + ip, 60), (digest(email), 10)):
                expires, count = self.windows.get(key, (now + 60, 0))
                if count >= maximum or (not count and len(self.windows) >= 50000):
                    raise ApiError("RATE_LIMITED", "请稍后重试。", 429)
                self.windows[key] = (expires, count + 1)


@dataclass(frozen=True)
class IssuedSession:
    info: SessionInfo
    token: str = field(repr=False)
    csrf: str = field(repr=False)


class IdentityService:
    def __init__(self, sessions: sessionmaker[Session], days: int):
        self.sessions = sessions
        self.lifetime = timedelta(days=days)

    def register(self, body: CredentialsRequest, previous: str | None):
        with _hash_slots:
            password_hash = _hasher.hash(body.password)
        with self.sessions.begin() as db:
            user_id = repo.create_user(db, body.email, password_hash)
            if user_id is None:
                raise ApiError("REGISTRATION_CONFLICT", "无法注册，请检查信息或尝试登录。", 409)
            return self._issue(db, user_id, body.email, previous)

    def login(self, body: CredentialsRequest, previous: str | None):
        with self.sessions() as db:
            user = repo.find_user(db, body.email)
        with _hash_slots:
            try:
                valid = _hasher.verify(user.password_hash if user else _dummy, body.password)
            except VerifyMismatchError:
                valid = False
        if not valid or not user or user.disabled_at:
            raise ApiError("UNAUTHENTICATED", "邮箱或密码错误。", 401)
        with self.sessions.begin() as db:
            current = repo.find_user(db, body.email)
            if not current or current.disabled_at or current.password_hash != user.password_hash:
                raise ApiError("UNAUTHENTICATED", "邮箱或密码错误。", 401)
            return self._issue(db, current.id, body.email, previous)

    def _issue(self, db, user_id, email, previous):
        if previous:
            repo.revoke(db, digest(previous))
        token, csrf = token_urlsafe(32), token_urlsafe(32)
        expires = utc_now() + self.lifetime
        repo.create_session(db, user_id, digest(token), digest(csrf), expires)
        return IssuedSession(
            SessionInfo(user_id=user_id, email=email, expires_at=expires), token, csrf
        )

    def get_session(self, token: str):
        with self.sessions() as db:
            return repo.find_session(db, digest(token))

    def logout(self, token: str):
        with self.sessions.begin() as db:
            repo.revoke(db, digest(token))
