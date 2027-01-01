import uuid
from typing import Annotated

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from fastapi import status as http_status

from app.db import SessionDep
from app.models import Category, Event, EventStatus, Priority
from app.schemas import (
    ChangedEvents,
    ErrorResponse,
    EventDetail,
    EventIds,
    EventIngest,
    EventPage,
    EventSummary,
    EventUpdate,
)
from app.services import events as service

router = APIRouter(prefix="/events", tags=["events"])

NOT_FOUND = {404: {"model": ErrorResponse, "description": "No such event"}}


async def get_event_or_404(event_id: uuid.UUID, session: SessionDep) -> Event:
    event = await service.get(session, event_id)
    if event is None:
        raise HTTPException(http_status.HTTP_404_NOT_FOUND, "Event not found")
    return event


EventDep = Annotated[Event, Depends(get_event_or_404, scope="function")]


@router.post(
    "/ingest",
    status_code=http_status.HTTP_202_ACCEPTED,
    responses={200: {"model": EventDetail, "description": "Already ingested; nothing changed"}},
)
async def ingest_event(
    payload: EventIngest,
    request: Request,
    response: Response,
    background_tasks: BackgroundTasks,
    session: SessionDep,
) -> EventDetail:
    """Store an event and triage it in the background.

    Sending the same `source` and `external_id` again returns the stored event.
    """
    event, created = await service.ingest(session, payload)
    if created:
        background_tasks.add_task(request.app.state.worker.run, event.id)
    else:
        response.status_code = http_status.HTTP_200_OK
    return EventDetail.model_validate(event)


@router.post("/close")
async def close_events(body: EventIds, session: SessionDep) -> ChangedEvents:
    """Resolve several events at once. Returns the ones that were still open."""
    return ChangedEvents(ids=await service.close(session, body.ids))


@router.post("/reopen")
async def reopen_events(
    body: EventIds, request: Request, background_tasks: BackgroundTasks, session: SessionDep
) -> ChangedEvents:
    """Undo closing events. Returns the ones that were closed."""
    ids = await service.reopen(session, body.ids)
    background_tasks.add_task(request.app.state.worker.run_all, ids)
    return ChangedEvents(ids=ids)


@router.post("/retriage", status_code=http_status.HTTP_202_ACCEPTED)
async def retriage_events(
    body: EventIds, request: Request, background_tasks: BackgroundTasks, session: SessionDep
) -> ChangedEvents:
    """Triage open events again, for example after changing the preferences.

    Events whose priority the user has corrected are left alone.
    """
    ids = await service.requeue(session, body.ids)
    background_tasks.add_task(request.app.state.worker.run_all, ids)
    return ChangedEvents(ids=ids)


@router.get("")
async def list_events(
    session: SessionDep,
    status: Annotated[
        list[EventStatus] | None, Query(description="Repeat to match any of several")
    ] = None,
    priority: Priority | None = None,
    category: Category | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=2**31)] = 0,
) -> EventPage:
    """List events, newest first."""
    events, total = await service.list_page(
        session, statuses=status, priority=priority, category=category, limit=limit, offset=offset
    )
    return EventPage(
        items=[EventSummary.model_validate(event) for event in events],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{event_id}", responses=NOT_FOUND)
async def get_event(event: EventDep) -> EventDetail:
    return EventDetail.model_validate(event)


@router.patch(
    "/{event_id}",
    responses=NOT_FOUND | {409: {"model": ErrorResponse, "description": "Not triaged yet"}},
)
async def update_event(event: EventDep, changes: EventUpdate, session: SessionDep) -> EventDetail:
    """Resolve or archive an event, set its notes, or correct its priority."""
    if changes.priority is not None and event.triage is None:
        raise HTTPException(http_status.HTTP_409_CONFLICT, "Event has not been triaged yet")
    return EventDetail.model_validate(await service.apply_update(session, event, changes))
