import unicodedata

from email_validator import validate_email


def _reject_controls(value: str) -> None:
    if any(unicodedata.category(char) in {"Cc", "Cs"} for char in value):
        raise ValueError("invalid character")


def normalize_email(email: str) -> str:
    _reject_controls(email)
    if len(email) > 320:
        raise ValueError("invalid length")
    address = validate_email(email.strip().lower(), check_deliverability=False)
    return f"{address.local_part}@{address.ascii_domain}"


def validate_password(value: str) -> str:
    _reject_controls(value)
    if not 12 <= len(value) <= 128:
        raise ValueError("invalid password length")
    return value
