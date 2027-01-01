"""What the user has told triage: who they are, and which priorities it got wrong."""

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Event, Preferences

PREFERENCES_ID = 1
MAX_CORRECTIONS = 10  # each one makes every LLM call a little bigger


@dataclass(frozen=True)
class Guidance:
    about: str = ""
    corrections: tuple[dict[str, str], ...] = ()


async def get_about(session: AsyncSession) -> str:
    saved = await session.get(Preferences, PREFERENCES_ID)
    return saved.about if saved else ""


async def set_about(session: AsyncSession, about: str) -> None:
    await session.merge(Preferences(id=PREFERENCES_ID, about=about))
    await session.commit()


async def load_guidance(session: AsyncSession) -> Guidance:
    corrected = await session.scalars(
        select(Event)
        .where(Event.corrected_at.is_not(None))
        .order_by(Event.corrected_at.desc())
        .limit(MAX_CORRECTIONS)
    )
    return Guidance(
        about=await get_about(session),
        corrections=tuple(
            {
                "sender": event.sender,
                "subject": event.subject[:150],
                "category": str(event.category),
                "correct_priority": str(event.priority),
            }
            for event in corrected
        ),
    )
