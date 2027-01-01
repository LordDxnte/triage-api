from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi import FastAPI
from pydantic import ValidationError

from app.config import Settings

ROOT = Path(__file__).parent.parent


@pytest.mark.parametrize(
    ("given", "expected"),
    [
        ("postgres://u:p%40ss@host/db", "postgresql+asyncpg://u:p%40ss@host/db"),
        ("postgresql://u:p@host:5432/db", "postgresql+asyncpg://u:p@host:5432/db"),
        (
            "postgresql://u:p@host/db?sslmode=require&channel_binding=require",
            "postgresql+asyncpg://u:p@host/db?ssl=require",
        ),
        ("sqlite:///./local.db", "sqlite+aiosqlite:///./local.db"),
    ],
)
def test_database_url_gets_async_driver(given: str, expected: str) -> None:
    assert Settings(api_key="test-api-key", mock_llm=True, database_url=given).database_url == (
        expected
    )


@pytest.mark.parametrize(
    "values",
    [
        {"mock_llm": True},
        {"api_key": "test-api-key"},
        {"api_key": "test-api-key", "mock_llm": True, "telegram_bot_token": "token"},
        {"api_key": "test-api-key", "mock_llm": True, "mail_address": "me@example.com"},
        {"api_key": "test-api-key", "mock_llm": True, "database_url": "mysql://host/db"},
    ],
    ids=["no api key", "no groq key", "half of telegram", "half of mail", "unsupported database"],
)
def test_incomplete_settings_are_rejected(values: dict) -> None:
    with pytest.raises(ValidationError):
        Settings(**values)


def test_migrations_match_models(database_url: str) -> None:
    config = Config(ROOT / "alembic.ini")
    settings = Settings(api_key="test-api-key", mock_llm=True, database_url=database_url)
    config.attributes["database_url"] = settings.database_url
    command.upgrade(config, "head")
    command.check(config)
    command.downgrade(config, "base")


def test_openapi_schema(app: FastAPI) -> None:
    schema = app.openapi()
    operations = {
        (method.upper(), path): operation
        for path, methods in schema["paths"].items()
        for method, operation in methods.items()
    }
    assert set(operations) == {
        ("GET", "/health"),
        ("POST", "/v1/events/ingest"),
        ("GET", "/v1/events"),
        ("GET", "/v1/events/{event_id}"),
        ("PATCH", "/v1/events/{event_id}"),
        ("POST", "/v1/events/close"),
        ("POST", "/v1/events/reopen"),
        ("POST", "/v1/events/retriage"),
        ("GET", "/v1/stats"),
        ("GET", "/v1/preferences"),
        ("PUT", "/v1/preferences"),
    }
    for (_, path), operation in operations.items():
        assert ("security" in operation) == path.startswith("/v1")
