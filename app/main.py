import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator

from fastapi import APIRouter, FastAPI, Security
from fastapi.staticfiles import StaticFiles

from app.config import Settings, get_settings
from app.db import create_engine, create_session_factory
from app.routers import dashboard, events, health, preferences, stats
from app.schemas import ErrorResponse
from app.security import require_api_key
from app.services.llm import build_llm_client
from app.services.mailbox import build_mail_watcher
from app.services.telegram import build_notifier
from app.services.triage import TriageWorker


def configure_logging(level: str) -> None:
    logging.basicConfig(
        level=level.upper(), format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # httpx logs full URLs at INFO, which would put the Telegram bot token in the logs.
    logging.getLogger("httpx").setLevel(logging.WARNING)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    state = app.state
    loops = [state.worker.recover_forever(state.settings.recovery_interval_seconds)]
    if state.mail_watcher:
        loops.append(state.mail_watcher.watch_forever(state.settings.mail_check_seconds))
    tasks = [asyncio.create_task(loop) for loop in loops]
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await state.llm.aclose()
        if state.notifier:
            await state.notifier.aclose()
        await state.engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    app = FastAPI(
        title="triage-api",
        version="0.1.0",
        description="Ingests events, triages them with an LLM, and alerts on the important ones.",
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = create_engine(settings.database_url)
    app.state.session_factory = create_session_factory(app.state.engine)
    app.state.llm = build_llm_client(settings)
    app.state.notifier = build_notifier(settings)
    app.state.worker = TriageWorker(
        app.state.session_factory,
        app.state.llm,
        app.state.notifier,
        max_attempts=settings.llm_max_attempts,
        stale_after_seconds=settings.stale_after_seconds,
    )
    app.state.mail_watcher = build_mail_watcher(
        settings, app.state.session_factory, app.state.worker
    )

    v1 = APIRouter(
        prefix="/v1",
        dependencies=[Security(require_api_key)],
        responses={401: {"model": ErrorResponse, "description": "Invalid or missing API key"}},
    )
    v1.include_router(events.router)
    v1.include_router(stats.router)
    v1.include_router(preferences.router)

    app.include_router(health.router)
    app.include_router(v1)
    app.include_router(dashboard.router)
    app.mount("/static", StaticFiles(directory=dashboard.STATIC_DIR), name="static")
    return app
