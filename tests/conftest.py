import os
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.main import create_app
from app.models import Base

API_KEY = "test-api-key"


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the developer's own environment and .env file out of the tests."""
    for field in Settings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


@pytest.fixture
def database_url(tmp_path: Path) -> str:
    """A temporary SQLite file, or TEST_DATABASE_URL if set. Its events table gets dropped!"""
    sqlite_url = f"sqlite+aiosqlite:///{(tmp_path / 'test.db').as_posix()}"
    return os.environ.get("TEST_DATABASE_URL") or sqlite_url


@pytest.fixture
async def app(database_url: str) -> AsyncIterator[FastAPI]:
    app = create_app(
        Settings(
            api_key=API_KEY,
            mock_llm=True,
            database_url=database_url,
        )
    )
    async with app.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield app
    async with app.state.engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await app.state.engine.dispose()


@pytest.fixture
async def anonymous(app: FastAPI) -> AsyncIterator[AsyncClient]:
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client


@pytest.fixture
async def client(app: FastAPI) -> AsyncIterator[AsyncClient]:
    """An authenticated client. Background tasks have finished by the time a call returns."""
    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
        headers={"X-API-Key": API_KEY},
    ) as client:
        yield client


def make_payload(external_id: str = "msg-1", **overrides: str) -> dict[str, str]:
    return {
        "source": "email",
        "external_id": external_id,
        "sender": "dana@example.com",
        "subject": "Question",
        "body": "How do I export my data?",
    } | overrides
