import base64
import binascii
import hashlib
import hmac
import json
from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias
from uuid import UUID


Scalar: TypeAlias = str | int | float | bool | datetime | None


@dataclass(frozen=True)
class CursorPayload:
    sort_values: list[str | int | float | bool | None]
    id: UUID
    filters_fingerprint: str


class CursorError(ValueError):
    code = "CURSOR_INVALID"

    def __init__(self) -> None:
        super().__init__("分页游标无效，请重新查询。")


def _b64encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    raw = base64.b64decode(value + "=" * (-len(value) % 4), altchars=b"-_", validate=True)
    if _b64encode(raw) != value:
        raise CursorError
    return raw


def _serialize_scalar(value: Scalar) -> str | int | float | bool | None:
    if isinstance(value, datetime):
        if value.tzinfo is None:
            raise CursorError
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    raise CursorError


def encode_cursor(
    sort_values: list[Scalar], id: UUID, filters_fingerprint: str, secret: bytes
) -> str:
    if not secret:
        raise CursorError
    body = json.dumps(
        {
            "sort_values": [_serialize_scalar(value) for value in sort_values],
            "id": str(id),
            "filters_fingerprint": filters_fingerprint,
        },
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    signature = hmac.digest(secret, body, hashlib.sha256)
    return f"{_b64encode(body)}.{_b64encode(signature)}"


def decode_cursor(cursor: str, expected_fingerprint: str, secret: bytes) -> CursorPayload:
    try:
        if not secret or len(cursor) > 4096:
            raise CursorError
        encoded_body, encoded_signature = cursor.split(".")
        body, signature = _b64decode(encoded_body), _b64decode(encoded_signature)
        if not hmac.compare_digest(signature, hmac.digest(secret, body, hashlib.sha256)):
            raise CursorError
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict) or set(payload) != {
            "sort_values", "id", "filters_fingerprint"
        }:
            raise CursorError
        if not isinstance(payload["sort_values"], list) or not all(
            isinstance(value, (str, int, float, bool)) or value is None
            for value in payload["sort_values"]
        ):
            raise CursorError
        if not isinstance(payload["filters_fingerprint"], str) or not hmac.compare_digest(
            payload["filters_fingerprint"], expected_fingerprint
        ):
            raise CursorError
        return CursorPayload(
            sort_values=payload["sort_values"],
            id=UUID(payload["id"]),
            filters_fingerprint=payload["filters_fingerprint"],
        )
    except (ValueError, TypeError, KeyError, UnicodeDecodeError, binascii.Error, json.JSONDecodeError):
        raise CursorError from None
