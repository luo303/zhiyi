"""Built-in fixed worker handlers. Downstream features add explicit entries in registry."""

from app.services.jobs import JobContext


def noop_handler(context: JobContext) -> None:
    """A deliberately side-effect-free handler used only for worker/lease verification."""
    context.commit()


noop = noop_handler
