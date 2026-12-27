import base64
import hashlib
from datetime import UTC, datetime, timedelta

import jwt as pyjwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import Settings

_password_hasher = PasswordHasher()


class SecretDecryptionError(RuntimeError):
    """Stored BYOK credential cannot be decrypted with the current app key."""


def hash_password(password: str) -> str:
    return _password_hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _password_hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def create_access_token(user_id: int, settings: Settings) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user_id),
        "iat": now,
        "exp": now + timedelta(minutes=settings.access_token_expire_minutes),
    }
    return pyjwt.encode(
        payload, settings.app_secret_key.get_secret_value(), algorithm="HS256"
    )


def decode_access_token(token: str, settings: Settings) -> int | None:
    try:
        payload = pyjwt.decode(
            token,
            settings.app_secret_key.get_secret_value(),
            algorithms=["HS256"],
            leeway=2,
            options={"require": ["exp", "sub"]},
        )
        return int(payload["sub"])
    except (pyjwt.InvalidTokenError, KeyError, TypeError, ValueError):
        return None


def _fernet(settings: Settings) -> Fernet:
    material = ("zhiyi-byok:" + settings.app_secret_key.get_secret_value()).encode()
    key = base64.urlsafe_b64encode(hashlib.sha256(material).digest())
    return Fernet(key)


def encrypt_secret(value: str, settings: Settings) -> str:
    return _fernet(settings).encrypt(value.encode("utf-8")).decode("ascii")


def decrypt_secret(value: str, settings: Settings) -> str:
    try:
        return _fernet(settings).decrypt(value.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise SecretDecryptionError("无法解密已保存的 API Key") from exc
