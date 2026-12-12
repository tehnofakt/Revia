from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings

PROJECT = Path(__file__).resolve().parents[1]


def migrate(settings: Settings) -> None:
    settings.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    conf = Config(str(PROJECT / "alembic.ini"))
    conf.attributes["url"] = settings.db_url
    command.upgrade(conf, "head")


def database(settings: Settings) -> tuple[AsyncEngine, async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(settings.db_url, hide_parameters=True, pool_size=1, max_overflow=0)

    @event.listens_for(engine.sync_engine, "connect")
    def configure(connection: Any, record: object) -> None:
        cursor = connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA secure_delete=ON")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.execute("PRAGMA journal_mode=DELETE")
        finally:
            cursor.close()

    return engine, async_sessionmaker(engine, expire_on_commit=False)
