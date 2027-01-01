from fastapi import APIRouter

from app.db import SessionDep
from app.schemas import Stats
from app.services import events as service

router = APIRouter(tags=["stats"])


@router.get("/stats")
async def get_stats(session: SessionDep) -> Stats:
    """Count events by status, priority and category."""
    return await service.get_stats(session)
