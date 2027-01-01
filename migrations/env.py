import asyncio

from alembic import context

from app.config import get_settings
from app.db import create_engine
from app.models import Base

# Tests pass their own URL; otherwise use the application's DATABASE_URL.
database_url = context.config.attributes.get("database_url") or get_settings().database_url


def run_offline() -> None:
    context.configure(url=database_url, target_metadata=Base.metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_sync(connection) -> None:
    # Batch mode lets future ALTERs work on SQLite.
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()


async def run_online() -> None:
    engine = create_engine(database_url)
    async with engine.connect() as connection:
        await connection.run_sync(run_sync)
    await engine.dispose()


if context.is_offline_mode():
    run_offline()
else:
    asyncio.run(run_online())
