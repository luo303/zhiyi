"""Fixed task-type -> handler allowlist; task payloads never choose imports or callables."""

from collections.abc import Mapping

from app.services.jobs import Handler
from app.worker.handlers import noop_handler


class UnregisteredTaskError(LookupError):
    """Raised when a task type is not in the fixed handler registry."""


HANDLERS: dict[str, Handler] = {"noop": noop_handler}


def resolve_handler(
    task_type: str, registry: Mapping[str, Handler] | None = None
) -> Handler:
    table = HANDLERS if registry is None else registry
    if not isinstance(task_type, str) or task_type not in table:
        raise UnregisteredTaskError("task type is not registered")
    handler = table[task_type]
    if not callable(handler):
        raise UnregisteredTaskError("registered handler is not callable")
    return handler
