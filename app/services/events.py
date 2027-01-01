import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime
from enum import StrEnum

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Category, Event, EventStatus, Priority, utcnow
from app.schemas import EventIngest, EventUpdate, Stats

CLOSED = (EventStatus.RESOLVED, EventStatus.ARCHIVED)
TRIAGE_FIELDS = (
    "priority",
    "category",
    "summary",
    "suggested_reply",
    "confidence",
    "latency_ms",
    "triaged_at",
    "error_message",
)


async def ingest(
    session: AsyncSession, payload: EventIngest, created_at: datetime | None = None
) -> tuple[Event, bool]:
    """Store the event, or return the one already stored. The flag is True when it is new."""
    event = Event(**payload.model_dump(), created_at=created_at or utcnow())
    session.add(event)
    try:
        # The unique constraint decides, so simultaneous duplicates are handled as well.
        await session.commit()
    except IntegrityError:
        await session.rollback()
        existing = await session.scalar(
            select(Event).where(
                Event.source == payload.source, Event.external_id == payload.external_id
            )
        )
        if existing is None:
            raise
        return existing, False
    return event, True


async def get(session: AsyncSession, event_id: uuid.UUID) -> Event | None:
    return await session.get(Event, event_id)


async def list_page(
    session: AsyncSession,
    *,
    statuses: Sequence[EventStatus] | None,
    priority: Priority | None,
    category: Category | None,
    limit: int,
    offset: int,
) -> tuple[list[Event], int]:
    filters = [
        column == value
        for column, value in (
            (Event.priority, priority),
            (Event.category, category),
        )
        if value is not None
    ]
    if statuses:
        filters.append(Event.status.in_(statuses))
    total = await session.scalar(select(func.count()).select_from(Event).where(*filters))
    events = await session.scalars(
        select(Event)
        .where(*filters)
        .order_by(Event.created_at.desc(), Event.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(events), total or 0


async def apply_update(session: AsyncSession, event: Event, changes: EventUpdate) -> Event:
    if changes.priority is not None:
        event.corrected_at = utcnow()
    for field, value in changes.model_dump(exclude_unset=True).items():
        setattr(event, field, value)
    await session.commit()
    # Triage may have finished in between; return what is really stored.
    await session.refresh(event)
    return event


async def close(session: AsyncSession, ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """Resolve the events that are still open, and say which those were."""
    return await _change(session, ids, Event.status.not_in(CLOSED), status=EventStatus.RESOLVED)


async def reopen(session: AsyncSession, ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """Undo `close`. Events that were never triaged go back in the queue."""
    closed = Event.status.in_(CLOSED)
    triaged = Event.triaged_at.is_not(None)
    return [
        *await _change(session, ids, closed & triaged, status=EventStatus.TRIAGED),
        *await _change(session, ids, closed, status=EventStatus.QUEUED, error_message=None),
    ]


async def requeue(session: AsyncSession, ids: Sequence[uuid.UUID]) -> list[uuid.UUID]:
    """Queue open events to be triaged again, except those the user has corrected."""
    return await _change(
        session,
        ids,
        Event.status.in_((EventStatus.TRIAGED, EventStatus.FAILED)) & Event.corrected_at.is_(None),
        status=EventStatus.QUEUED,
        **dict.fromkeys(TRIAGE_FIELDS),
    )


async def _change(
    session: AsyncSession, ids: Sequence[uuid.UUID], condition, **values
) -> list[uuid.UUID]:
    changed = await session.scalars(
        update(Event)
        .where(Event.id.in_(ids), condition)
        .values(**values)
        .returning(Event.id)
        .execution_options(synchronize_session=False)
    )
    changed_ids = list(changed)
    await session.commit()
    return changed_ids


async def get_stats(session: AsyncSession, categories: Iterable[Category]) -> Stats:
    """Count events. `categories` are always listed, even when nothing is in them."""
    by_status = await _count_by(session, Event.status, EventStatus)
    return Stats(
        total=sum(by_status.values()),
        by_status=by_status,
        by_priority=await _count_by(session, Event.priority, Priority),
        by_category=await _count_by(session, Event.category, categories),
    )


async def _count_by(session: AsyncSession, column, always: Iterable[StrEnum]) -> dict:
    rows = await session.execute(
        select(column, func.count()).where(column.is_not(None)).group_by(column)
    )
    return dict.fromkeys(always, 0) | {value: count for value, count in rows}
