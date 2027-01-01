from fastapi import APIRouter, Request

from app.db import SessionDep
from app.schemas import Stats
from app.services import events as service
from app.services.profiles import PROFILES

router = APIRouter(tags=["stats"])


@router.get("/stats")
async def get_stats(request: Request, session: SessionDep) -> Stats:
    """Count events by status, priority and category."""
    profile = PROFILES[request.app.state.settings.triage_profile]
    return await service.get_stats(session, profile.categories)
