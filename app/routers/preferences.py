from fastapi import APIRouter

from app.db import SessionDep
from app.schemas import PreferencesBody
from app.services import preferences as service

router = APIRouter(prefix="/preferences", tags=["preferences"])


@router.get("")
async def get_preferences(session: SessionDep) -> PreferencesBody:
    return PreferencesBody(about=await service.get_about(session))


@router.put("")
async def set_preferences(body: PreferencesBody, session: SessionDep) -> PreferencesBody:
    """Describe the user. Later triage judges what matters to them by it."""
    await service.set_about(session, body.about)
    return body
