import logging
from typing import Any
from urllib.parse import urlsplit, urlunsplit


SENSITIVE_NAMES = {
    "authorization", "api_key", "token", "secret", "password",
    "cookie", "set_cookie",
}


def redact_url(value: str) -> str:
    try:
        parsed = urlsplit(value)
        if not parsed.scheme or not parsed.netloc:
            return value
        hostname = parsed.hostname or ""
        if ":" in hostname:
            hostname = f"[{hostname}]"
        if parsed.port:
            hostname = f"{hostname}:{parsed.port}"
        query = "[REDACTED]" if parsed.query else ""
        return urlunsplit((parsed.scheme, hostname, parsed.path, query, ""))
    except ValueError:
        return "[REDACTED_URL]"


def redact(value: Any, key: str = "") -> Any:
    normalized = key.lower().replace("-", "_")
    if normalized in SENSITIVE_NAMES or any(
        normalized.endswith(f"_{name}") for name in SENSITIVE_NAMES
    ):
        return "[REDACTED]"
    if normalized in {"url", "base_url", "uri"} and isinstance(value, str):
        return redact_url(value)
    if isinstance(value, dict):
        return {
            str(item_key): redact(item_value, str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [redact(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact(item) for item in value)
    return value


class SecretRedactionFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        for key, value in list(vars(record).items()):
            if key in {"args", "msg", "exc_info", "exc_text", "stack_info"}:
                continue
            setattr(record, key, redact(value, key))
        return True


def configure_logging(level: str = "INFO") -> None:
    handler = logging.StreamHandler()
    handler.addFilter(SecretRedactionFilter())
    handler.setFormatter(
        logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s")
    )
    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)
