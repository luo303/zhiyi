import pytest
from app.domain.identity import normalize_email, validate_password


def test_normalize():
    assert normalize_email("  Me@BÜCHER.de ") == "me@xn--bcher-kva.de"


@pytest.mark.parametrize(
    "email", ["invalid", "x..y@host.com", "x@a.com\n", "a\x00@b.com", "x" * 321]
)
def test_email_rejected(email):
    with pytest.raises(ValueError):
        normalize_email(email)


@pytest.mark.parametrize("value", ["文" * 11, "x" * 129, "y" * 14 + "\x00", "\n" + "z" * 12])
def test_password_rejected(value):
    with pytest.raises(ValueError):
        validate_password(value)


def test_unicode_length():
    for length in (12, 128):
        validate_password("🍏" * length)
