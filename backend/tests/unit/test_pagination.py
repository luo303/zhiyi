import base64
import json
from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.domain.common import CursorError, CursorPayload, decode_cursor, encode_cursor


SECRET = b"test-only-cursor-hmac-key"


def test_cursor_round_trip_uses_stable_payload() -> None:
    item_id = uuid4()
    timestamp = datetime(2026, 12, 24, 10, 0, tzinfo=UTC)
    cursor = encode_cursor([timestamp], item_id, "course-filter", SECRET)

    assert decode_cursor(cursor, "course-filter", SECRET) == CursorPayload(
        sort_values=["2026-12-24T10:00:00Z"], id=item_id, filters_fingerprint="course-filter"
    )
    encoded_payload, encoded_signature = cursor.split(".")
    assert "signature" not in json.loads(
        base64.urlsafe_b64decode(encoded_payload + "=" * (-len(encoded_payload) % 4))
    )
    assert len(base64.urlsafe_b64decode(encoded_signature + "==")) == 32


@pytest.mark.parametrize("mutation", ["signature", "filters", "base64", "json", "secret", "shape", "non-canonical"])
def test_invalid_cursor_is_rejected(mutation: str) -> None:
    item_id = uuid4()
    cursor = encode_cursor(["value"], item_id, "filter", SECRET)
    expected_filter = "filter"
    secret = SECRET

    if mutation == "signature":
        cursor = cursor[:-1] + ("A" if cursor[-1] != "A" else "B")
    elif mutation == "filters":
        expected_filter = "different"
    elif mutation == "base64":
        cursor = "not-base64!"
    elif mutation == "json":
        cursor = base64.urlsafe_b64encode(b"{").decode().rstrip("=")
    elif mutation == "secret":
        secret = b"other-secret"
    elif mutation == "shape":
        cursor = base64.urlsafe_b64encode(b"[]").decode().rstrip("=")
    elif mutation == "non-canonical":
        cursor = cursor[:-1] + chr(ord(cursor[-1]) ^ 1)

    with pytest.raises(CursorError) as error:
        decode_cursor(cursor, expected_filter, secret)
    assert error.value.code == "CURSOR_INVALID"


def test_pagination_defaults_and_bounds() -> None:
    from app.schemas.common import PaginationQuery

    assert PaginationQuery().limit == 20
    assert PaginationQuery(limit=100).limit == 100
    with pytest.raises(ValueError):
        PaginationQuery(limit=101)
    with pytest.raises(ValueError):
        PaginationQuery(limit=0)
