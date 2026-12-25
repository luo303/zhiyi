"""Built-in fixed worker handlers; downstream features add explicit registry entries."""

from app.services.jobs import JobContext


def noop_handler(context: JobContext) -> None:
    """A deliberately side-effect-free handler used only for worker/lease verification."""
    context.commit()


noop = noop_handler

__all__ = ["noop", "noop_handler"]
