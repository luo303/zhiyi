"""Independent durable Worker loop: claim, heartbeat, fenced execution, graceful stop."""

import logging
import os
import random
import signal
from collections.abc import Callable, Mapping
from datetime import datetime
from threading import Event
from uuid import uuid4

from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings, get_settings
from app.core.logging import configure_logging
from app.core.time import utc_now
from app.db.session import create_engine, session_factory
from app.domain.jobs import (
    FailureKind,
    JobCancelledError,
    JobPermanentError,
    JobRetryableError,
    LeaseLostError,
)
from app.schemas.enums import JobState
from app.schemas.jobs import ClaimedTask
from app.services.jobs import Handler, JobContext, JobService
from app.worker.lease import LeaseKeeper
from app.worker.registry import HANDLERS, UnregisteredTaskError, resolve_handler

logger = logging.getLogger("zhiyi.worker")


class Worker:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        settings: Settings,
        *,
        worker_id: str | None = None,
        registry: Mapping[str, Handler] | None = None,
        clock: Callable[[], datetime] = utc_now,
        rng: Callable[[float, float], float] = random.uniform,
    ):
        self.sessions = sessions
        self.settings = settings
        self.worker_id = worker_id or f"zhiyi-worker-{os.getpid()}-{uuid4().hex[:12]}"
        self.registry = dict(HANDLERS if registry is None else registry)
        self.clock = clock
        self.service = JobService(sessions, settings, clock=clock, rng=rng)

    def _process(self, claim: ClaimedTask) -> None:
        try:
            handler = resolve_handler(claim.task_type, self.registry)
        except UnregisteredTaskError:
            self.service.record_failure(
                claim, FailureKind.PERMANENT, "UNREGISTERED_TASK_TYPE"
            )
            return

        keeper = LeaseKeeper(
            self.service,
            claim,
            self.settings.job_heartbeat_seconds,
            clock=self.clock,
        )
        keeper.start()
        try:
            try:
                handler(JobContext(claim, self.sessions, self.service))
            except LeaseLostError:
                return
            except JobCancelledError as error:
                self.service.record_failure(claim, FailureKind.CANCELLED, error.code)
                return
            except JobPermanentError as error:
                self.service.record_failure(claim, FailureKind.PERMANENT, error.code)
                return
            except JobRetryableError as error:
                self.service.record_failure(claim, FailureKind.RETRYABLE, error.code)
                return
            except Exception:
                # Never persist arbitrary exception text: it can include upstream secrets.
                self.service.record_failure(
                    claim, FailureKind.RETRYABLE, "HANDLER_ERROR"
                )
                return
            current = self.service.get_task(claim.id)
            if (
                current is not None
                and current.status is JobState.LEASED
                and current.lease_token == claim.lease_token
            ):
                self.service.record_failure(
                    claim, FailureKind.RETRYABLE, "HANDLER_DID_NOT_COMMIT"
                )
        finally:
            keeper.stop()

    def run_once(self, now: datetime | None = None) -> bool:
        claim = self.service.claim_next(self.worker_id, now or self.clock())
        if claim is None:
            return False
        self._process(claim)
        return True

    def run(self, stop_event: Event | None = None) -> None:
        stop = stop_event or Event()
        while not stop.is_set():
            now = self.clock()
            try:
                self.service.recover(now)
                claim = self.service.claim_next(self.worker_id, now)
            except Exception:
                logger.warning("worker_iteration_failed")
                stop.wait(self.settings.worker_poll_seconds)
                continue
            if claim is None:
                stop.wait(self.settings.worker_poll_seconds)
                continue
            if stop.is_set():
                # Graceful shutdown before work starts yields the lease without
                # consuming an attempt so another worker can pick it up.
                self.service.release_unstarted(claim, self.clock())
                break
            self._process(claim)


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    engine = create_engine(settings)
    sessions = session_factory(engine)
    stop = Event()

    def request_stop(signum, frame) -> None:
        stop.set()

    for signum in (
        signal.SIGINT,
        signal.SIGTERM,
        getattr(signal, "SIGBREAK", signal.SIGTERM),
    ):
        try:
            signal.signal(signum, request_stop)
        except (ValueError, OSError):
            pass

    worker = Worker(sessions, settings)
    logger.info("worker_started", extra={"context": {"worker_id": worker.worker_id}})
    try:
        worker.run(stop)
    except KeyboardInterrupt:
        pass
    finally:
        engine.dispose()
        logger.info("worker_stopped", extra={"context": {"worker_id": worker.worker_id}})
    return 0
