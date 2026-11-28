import logging
from collections.abc import AsyncIterator
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, event
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlmodel.ext.asyncio.session import AsyncSession

from backend.api import models  # noqa: F401  (registers tables)
from backend.api.config import settings

log = logging.getLogger(__name__)

engine = create_async_engine(f"sqlite+aiosqlite:///{settings.db_path}", connect_args={"timeout": 10})


@event.listens_for(engine.sync_engine, "connect")
def _sqlite_pragmas(conn, _):
    cur = conn.cursor()
    cur.execute("PRAGMA journal_mode=WAL")
    cur.execute("PRAGMA busy_timeout=5000")
    cur.execute("PRAGMA foreign_keys=ON")
    cur.close()


SessionLocal = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def _alembic_config(conn: Connection | None) -> Config:
    """Alembic config without an ini file: the API migrates on startup, also inside the Docker image."""
    cfg = Config()
    cfg.set_main_option("script_location", str(MIGRATIONS_DIR))
    cfg.attributes["connection"] = conn
    return cfg


def upgrade(conn: Connection, revision: str = "head") -> None:
    """Migrate the DB on ``conn`` (sync connection) to ``revision``. DBs from before Alembic are adopted by the
    baseline revision (``0001``), which only adds what is missing."""
    command.upgrade(_alembic_config(conn), revision)


def downgrade(conn: Connection, revision: str) -> None:
    command.downgrade(_alembic_config(conn), revision)


def head_revision() -> str | None:
    return ScriptDirectory.from_config(_alembic_config(None)).get_current_head()


async def init_db() -> None:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.batches_dir.mkdir(parents=True, exist_ok=True)
    async with engine.begin() as conn:
        await conn.run_sync(upgrade)
    log.info("database ready at %s", settings.db_path, extra={"db_path": str(settings.db_path)})


async def get_session() -> AsyncIterator[AsyncSession]:  # FastAPI dependency
    async with SessionLocal() as session:
        yield session
