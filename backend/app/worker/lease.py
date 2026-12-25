"""Lease heartbeat maintenance while a handler executes."""

from collections.abc import Callable
from datetime import datetime
from threading import Event, Thread

from app.core.time import utc_now
from app.schemas.jobs import ClaimedTask
from app.services.jobs import JobService


class LeaseKeeper:
    """Renew a claimed lease periodically; ownership is still fenced at commit."""

    def __init__(
        self,
        service: JobService,
        claim: ClaimedTask,
        interval_seconds: float,
        *,
        clock: Callable[[], datetime] = utc_now,
    ):
        if interval_seconds <= 0:
            raise ValueError("heartbeat interval must be positive")
        self.service = service
        self.claim = claim
        self.interval_seconds = interval_seconds
        self.clock = clock
        self._stop = Event()
        self._lost = Event()
        self._thread: Thread | None = None

    @property
    def lost(self) -> bool:
        return self._lost.is_set()

    def start(self) -> "LeaseKeeper":
        self._thread = Thread(
            target=self._run, name="zhiyi-lease-keeper", daemon=True
        )
        self._thread.start()
        return self

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                held = self.service.heartbeat(
                    self.claim.id,
                    self.claim.lease_token,
                    self.claim.attempts,
                    self.clock(),
                )
            except Exception:
                # Transient DB errors are retried at the next interval; commit fencing
                # remains the final authority on ownership.
                continue
            if not held:
                self._lost.set()
                return

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
            self._thread = None
