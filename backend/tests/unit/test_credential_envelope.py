from dataclasses import replace
from uuid import uuid4

import pytest
from pydantic import SecretStr

MASTER = "unit-test-master-key-0123456789abcdef"
CANARY = "sk-unit-test-secret-canary-9f8e7d6c5b4a"


def _cipher():
    from app.adapters.security.credentials import CredentialCipher

    return CredentialCipher(MASTER)


def _seal(cipher, *, owner=None, profile=None, purpose="chat", key_version=1, secret=CANARY):
    owner = owner or uuid4()
    profile = profile or uuid4()
    record = cipher.seal(
        owner_id=owner,
        profile_id=profile,
        purpose=purpose,
        key_version=key_version,
        secret=SecretStr(secret),
    )
    identity = _identity(owner=owner, profile=profile, purpose=purpose, key_version=key_version)
    return record, identity, owner, profile


def _identity(*, owner, profile, purpose="chat", key_version=1):
    from app.adapters.security.credentials import CredentialIdentity

    return CredentialIdentity(
        owner_id=owner, profile_id=profile, purpose=purpose, key_version=key_version
    )


def test_seal_and_open_roundtrip_never_expose_plaintext() -> None:
    from app.adapters.security.credentials import EncryptedCredential, DecryptedCredential

    cipher = _cipher()
    record, identity, _, _ = _seal(cipher)
    assert isinstance(record, EncryptedCredential)
    assert len(record.wrap_nonce) == 12
    assert len(record.secret_nonce) == 12
    assert len(record.wrapped_dek) >= 48
    assert len(record.encrypted_secret) > len(CANARY)
    assert CANARY.encode() not in record.wrapped_dek
    assert CANARY.encode() not in record.encrypted_secret
    assert CANARY not in repr(record)
    assert CANARY not in str(record)

    decrypted = cipher.open(record, identity)
    assert isinstance(decrypted, DecryptedCredential)
    assert decrypted.reveal() == CANARY
    assert CANARY not in repr(decrypted)
    assert CANARY not in str(decrypted)
    assert CANARY not in str(decrypted.identity)


def test_each_seal_uses_fresh_dek_and_independent_nonces() -> None:
    cipher = _cipher()
    first, identity, owner, profile = _seal(cipher)
    second = cipher.seal(
        owner_id=owner,
        profile_id=profile,
        purpose="chat",
        key_version=1,
        secret=SecretStr(CANARY),
    )
    assert first.wrapped_dek != second.wrapped_dek
    assert first.encrypted_secret != second.encrypted_secret
    assert first.wrap_nonce != second.wrap_nonce
    assert first.secret_nonce != second.secret_nonce
    assert first.wrap_nonce != first.secret_nonce
    assert cipher.open(second, identity).reveal() == CANARY


@pytest.mark.parametrize(
    "tamper",
    ["wrapped_dek", "encrypted_secret", "wrap_nonce", "secret_nonce"],
)
def test_tampering_any_ciphertext_or_nonce_is_rejected(tamper: str) -> None:
    from app.adapters.security.credentials import CredentialError

    cipher = _cipher()
    record, identity, _, _ = _seal(cipher)
    value = bytearray(getattr(record, tamper))
    value[0] ^= 0x80
    tampered = replace(record, **{tamper: bytes(value)})
    with pytest.raises(CredentialError) as error:
        cipher.open(tampered, identity)
    assert CANARY not in str(error.value)
    assert CANARY not in repr(error.value)


@pytest.mark.parametrize(
    "change",
    ["owner_id", "profile_id", "purpose", "key_version"],
)
def test_aad_binds_owner_profile_purpose_and_version(change: str) -> None:
    from app.adapters.security.credentials import CredentialError

    cipher = _cipher()
    record, identity, owner, profile = _seal(cipher)
    updates = {
        "owner_id": uuid4(),
        "profile_id": uuid4(),
        "purpose": "learning",
        "key_version": 2,
    }
    with pytest.raises(CredentialError):
        cipher.open(record, replace(identity, **{change: updates[change]}))
    assert cipher.open(record, identity).reveal() == CANARY


def test_wrong_master_key_and_short_master_key_are_rejected() -> None:
    from app.adapters.security.credentials import CredentialCipher, CredentialError

    cipher = _cipher()
    record, identity, _, _ = _seal(cipher)
    with pytest.raises(CredentialError):
        CredentialCipher("another-unit-test-master-key-0123456789abcdef").open(record, identity)
    with pytest.raises(ValueError):
        CredentialCipher("too-short")
    with pytest.raises(ValueError):
        cipher.seal(
            owner_id=identity.owner_id,
            profile_id=identity.profile_id,
            purpose="chat",
            key_version=1,
            secret=SecretStr(""),
        )


def test_cipher_rejects_invalid_identity_parts() -> None:
    cipher = _cipher()
    with pytest.raises(ValueError):
        _seal(cipher, purpose="embedding")
    with pytest.raises(ValueError):
        _seal(cipher, key_version=0)
