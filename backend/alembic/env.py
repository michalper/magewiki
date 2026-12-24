import asyncio
from logging.config import fileConfig

from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from alembic import context
from app import models  # noqa: F401
from app.config import settings
from app.db import Base
from app.embedding_column import match_embedding_column

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    context.configure(
        url=settings.database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()
        command = getattr(config.cmd_opts, "cmd", (None,))[0]
        if getattr(command, "__name__", "") == "upgrade" and config.cmd_opts.revision in ("head", "heads"):
            match_embedding_column(connection, settings.embedding_dimensions)


async def run_migrations_online() -> None:
    connectable: AsyncEngine = create_async_engine(settings.database_url)

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
