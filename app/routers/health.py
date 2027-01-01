import asyncio
import logging

from fastapi import APIRouter, Request, Response, status
from sqlalchemy import text

from app.schemas import Health

logger = logging.getLogger(__name__)
router = APIRouter(tags=["health"])

DB_CHECK_TIMEOUT_SECONDS = 5


@router.get("/health", responses={503: {"model": Health, "description": "Database unavailable"}})
async def health(request: Request, response: Response) -> Health:
    try:
        async with asyncio.timeout(DB_CHECK_TIMEOUT_SECONDS):
            async with request.app.state.session_factory() as session:
                await session.execute(text("SELECT 1"))
    except Exception as exc:
        logger.error("Database health check failed: %s", type(exc).__name__)
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
        return Health(status="degraded", database="unavailable")
    return Health(status="ok", database="ok")
