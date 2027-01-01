import asyncio
import logging
import time
import uuid
from datetime import datetime, timedelta

from sqlalchemy import select, update

from app.db import SessionFactory
from app.models import Event, EventStatus, Priority, utcnow
from app.schemas import TriageResult
from app.services.llm import LLMClient, LLMError, RetryableLLMError
from app.services.telegram import TelegramNotifier

logger = logging.getLogger(__name__)

ALERT_PRIORITIES = {Priority.HIGH, Priority.URGENT}
UNFINISHED = (EventStatus.QUEUED, EventStatus.PROCESSING)
MAX_BACKOFF_SECONDS = 45.0  # rate limits on the free Groq tier reset within a minute
MAX_ERROR_LENGTH = 1_000
RECOVERY_BATCH_SIZE = 50


class TriageWorker:
    def __init__(
        self,
        session_factory: SessionFactory,
        llm: LLMClient,
        notifier: TelegramNotifier | None = None,
        *,
        max_attempts: int = 3,
        backoff_seconds: float = 1.0,
        stale_after_seconds: float = 600.0,
    ) -> None:
        self._session_factory = session_factory
        self._llm = llm
        self._notifier = notifier
        self._max_attempts = max_attempts
        self._backoff_seconds = backoff_seconds
        self._stale_after = timedelta(seconds=stale_after_seconds)

    async def run(self, event_id: uuid.UUID) -> None:
        """Triage a newly queued event. Does nothing if it is no longer queued."""
        await self._run(event_id, Event.status == EventStatus.QUEUED)

    async def recover_stale(self) -> int:
        """Triage events whose background task was lost, for example in a restart."""
        is_stale = self._is_stale(utcnow() - self._stale_after)
        async with self._session_factory() as session:
            event_ids = (
                await session.scalars(
                    select(Event.id)
                    .where(is_stale)
                    .order_by(Event.created_at)
                    .limit(RECOVERY_BATCH_SIZE)
                )
            ).all()
        for event_id in event_ids:
            logger.info("Recovering unfinished event %s", event_id)
            await self._run(event_id, is_stale)
        return len(event_ids)

    async def recover_forever(self, interval_seconds: float) -> None:
        while True:
            try:
                await self.recover_stale()
            except Exception:
                logger.exception("Recovery pass failed; trying again in %ss", interval_seconds)
            await asyncio.sleep(interval_seconds)

    @staticmethod
    def _is_stale(cutoff: datetime):
        return Event.status.in_(UNFINISHED) & (Event.updated_at < cutoff)

    async def _run(self, event_id: uuid.UUID, claimable) -> None:
        try:
            await self._claim_and_triage(event_id, claimable)
        except Exception:
            # Typically a database failure. The event stays unfinished, so recovery picks it up.
            logger.exception("Triage of event %s was interrupted", event_id)

    async def _claim_and_triage(self, event_id: uuid.UUID, claimable) -> None:
        event = await self._claim(event_id, claimable)
        if event is None:
            return

        started = time.perf_counter()
        try:
            result = await self._call_llm(event)
        except Exception as exc:
            if not isinstance(exc, LLMError):
                logger.exception("Unexpected error while triaging event %s", event_id)
            message = f"{type(exc).__name__}: {exc}"[:MAX_ERROR_LENGTH]
            logger.warning("Triage of event %s failed: %s", event_id, message)
            await self._finish(event_id, status=EventStatus.FAILED, error_message=message)
            return

        saved = await self._finish(
            event_id,
            status=EventStatus.TRIAGED,
            error_message=None,
            latency_ms=round((time.perf_counter() - started) * 1000),
            triaged_at=utcnow(),
            **result.model_dump(),
        )
        if saved is None:
            logger.info("Event %s was closed during triage; result discarded", event_id)
        elif self._notifier and saved.priority in ALERT_PRIORITIES:
            await self._notifier.send_alert(saved)

    async def _claim(self, event_id: uuid.UUID, claimable) -> Event | None:
        """Atomically take the event, so that it is never triaged by two workers at once."""
        return await self._update(event_id, claimable, status=EventStatus.PROCESSING)

    async def _finish(self, event_id: uuid.UUID, **values) -> Event | None:
        """Save the outcome, unless someone resolved or archived the event in the meantime."""
        return await self._update(event_id, Event.status == EventStatus.PROCESSING, **values)

    async def _update(self, event_id: uuid.UUID, condition, **values) -> Event | None:
        async with self._session_factory() as session:
            updated = await session.execute(
                update(Event)
                .where(Event.id == event_id, condition)
                .values(**values)
                .execution_options(synchronize_session=False)
            )
            event = await session.get(Event, event_id) if updated.rowcount else None
            await session.commit()
            return event

    async def _call_llm(self, event: Event) -> TriageResult:
        attempt = 1
        while True:
            try:
                return await self._llm.triage(event)
            except RetryableLLMError as exc:
                if attempt >= self._max_attempts:
                    raise
                delay = exc.retry_after
                if delay is None:
                    delay = self._backoff_seconds * 2 ** (attempt - 1)
                logger.info("Attempt %s for event %s failed: %s", attempt, event.id, exc)
                await asyncio.sleep(min(delay, MAX_BACKOFF_SECONDS))
                attempt += 1
