"""Envelope encryption for user-supplied model API keys.

AES-256-GCM with a random 256-bit DEK per credential. The deployment master
key is expanded with HKDF-SHA256 into a wrapping KEK; both the wrapped DEK and
the API key use independent random 96-bit nonces and the same canonical AAD
bound to owner/profile/key version/purpose.
"""

import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import SecretStr

MASTER_KEY_MIN_BYTES = 32
DEK_BYTES = 32
NONCE_BYTES = 12
KEY_VERSION_MIN = 1
PURPOSES = frozenset({"chat", "learning"})
KEK_INFO = b"zhiyi/model-credential-kek/v1"
AAD_PREFIX = b"zhiyi/model-credential-aad/v1\x00"


class CredentialError(Exception):
    """Safe credential failure; never includes ciphertext, plaintext or keys."""

    def __init__(self, code: str = "MODEL_CREDENTIAL_INVALID") -> None:
        self.code = code
        super().__init__(code)


@dataclass(frozen=True)
class CredentialIdentity:
    owner_id: UUID
    profile_id: UUID
    purpose: str
    key_version: int

    def __post_init__(self) -> None:
        if not isinstance(self.owner_id, UUID) or not isinstance(self.profile_id, UUID):
            raise ValueError("invalid credential identity")
        if self.purpose not in PURPOSES:
            raise ValueError("invalid credential purpose")
        if (
            isinstance(self.key_version, bool)
            or not isinstance(self.key_version, int)
            or self.key_version < KEY_VERSION_MIN
        ):
            raise ValueError("invalid credential key version")


@dataclass(frozen=True, repr=False)
class EncryptedCredential:
    wrapped_dek: bytes
    encrypted_secret: bytes
    wrap_nonce: bytes
    secret_nonce: bytes
    key_version: int

    def __repr__(self) -> str:
        return (
            "EncryptedCredential("
            f"key_version={self.key_version}, "
            f"wrapped_dek=<{len(self.wrapped_dek)} bytes redacted>, "
            f"encrypted_secret=<{len(self.encrypted_secret)} bytes redacted>, "
            "nonces=<redacted>)"
        )

    __str__ = __repr__


class DecryptedCredential:
    """Short-lived decrypted credential; no secret appears in repr or str."""

    __slots__ = ("_secret", "identity")

    def __init__(self, secret: str, identity: CredentialIdentity) -> None:
        self._secret = secret
        self.identity = identity

    def reveal(self) -> str:
        return self._secret

    def __repr__(self) -> str:
        return (
            "DecryptedCredential("
            f"owner_id={self.identity.owner_id}, "
            f"profile_id={self.identity.profile_id}, "
            f"purpose={self.identity.purpose}, "
            f"key_version={self.identity.key_version}, secret=<redacted>)"
        )

    __str__ = __repr__


def _master_key_bytes(master_key: SecretStr | str | bytes) -> bytes:
    if isinstance(master_key, SecretStr):
        raw = master_key.get_secret_value().encode("utf-8")
    elif isinstance(master_key, str):
        raw = master_key.encode("utf-8")
    elif isinstance(master_key, bytes):
        raw = master_key
    else:
        raise ValueError("invalid model credential master key")
    if len(raw) < MASTER_KEY_MIN_BYTES:
        raise ValueError("model credential master key must be at least 32 bytes")
    return raw


def _aad(identity: CredentialIdentity) -> bytes:
    payload = json.dumps(
        {
            "key_version": identity.key_version,
            "owner_id": str(identity.owner_id),
            "profile_id": str(identity.profile_id),
            "purpose": identity.purpose,
        },
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return AAD_PREFIX + payload


class CredentialCipher:
    """Seal and open per-credential DEK envelopes using a deployment master key."""

    def __init__(
        self,
        master_key: SecretStr | str | bytes,
        *,
        rng: Callable[[int], bytes] = os.urandom,
    ) -> None:
        raw = _master_key_bytes(master_key)
        self._kek = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=KEK_INFO,
        ).derive(raw)
        self._rng = rng

    def _random(self, length: int) -> bytes:
        value = self._rng(length)
        if not isinstance(value, (bytes, bytearray)) or len(value) != length:
            raise ValueError("rng returned invalid length")
        return bytes(value)

    def seal(
        self,
        *,
        owner_id: UUID,
        profile_id: UUID,
        purpose: str,
        key_version: int,
        secret: SecretStr | str,
    ) -> EncryptedCredential:
        identity = CredentialIdentity(
            owner_id=owner_id,
            profile_id=profile_id,
            purpose=purpose,
            key_version=key_version,
        )
        if isinstance(secret, SecretStr):
            plaintext = secret.get_secret_value()
        elif isinstance(secret, str):
            plaintext = secret
        else:
            raise ValueError("invalid credential secret")
        if not plaintext or len(plaintext) > 4096:
            raise ValueError("invalid credential secret length")
        if any(ord(char) < 32 or ord(char) == 127 for char in plaintext):
            raise ValueError("invalid credential secret characters")
        dek = self._random(DEK_BYTES)
        wrap_nonce = self._random(NONCE_BYTES)
        secret_nonce = self._random(NONCE_BYTES)
        aad = _aad(identity)
        wrapped_dek = AESGCM(self._kek).encrypt(wrap_nonce, dek, aad)
        encrypted_secret = AESGCM(dek).encrypt(
            secret_nonce, plaintext.encode("utf-8"), aad
        )
        return EncryptedCredential(
            wrapped_dek=wrapped_dek,
            encrypted_secret=encrypted_secret,
            wrap_nonce=wrap_nonce,
            secret_nonce=secret_nonce,
            key_version=key_version,
        )

    def open(
        self, record: EncryptedCredential, identity: CredentialIdentity
    ) -> DecryptedCredential:
        if not isinstance(record, EncryptedCredential):
            raise CredentialError()
        if record.key_version != identity.key_version:
            raise CredentialError()
        if (
            len(record.wrap_nonce) != NONCE_BYTES
            or len(record.secret_nonce) != NONCE_BYTES
            or len(record.wrapped_dek) != DEK_BYTES + 16
            or not record.encrypted_secret
        ):
            raise CredentialError()
        aad = _aad(identity)
        try:
            dek = AESGCM(self._kek).decrypt(
                record.wrap_nonce, record.wrapped_dek, aad
            )
            plaintext = AESGCM(dek).decrypt(
                record.secret_nonce, record.encrypted_secret, aad
            )
            secret = plaintext.decode("utf-8")
        except (InvalidTag, ValueError, UnicodeDecodeError):
            raise CredentialError() from None
        if not secret:
            raise CredentialError()
        return DecryptedCredential(secret, identity)
