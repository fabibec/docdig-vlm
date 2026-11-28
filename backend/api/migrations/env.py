"""Alembic environment. Run through ``backend.api.db.upgrade`` (the app does this on startup), which hands in
an open sync connection; the CLI (``uv run alembic -c backend/api/migrations/alembic.ini …``) uses ``WEB_DB_PATH``.

``render_as_batch``: SQLite can't ALTER most things, so autogenerate writes ``batch_alter_table`` blocks.
"""

from alembic import context
from sqlalchemy import create_engine
from sqlmodel import SQLModel

from backend.api import models  # noqa: F401  (registers the tables on SQLModel.metadata)

target_metadata = SQLModel.metadata


def _run(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata, render_as_batch=True, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


connection = context.config.attributes.get("connection")
if connection is not None:
    _run(connection)
else:  # alembic CLI (revision --autogenerate, history, …)
    from backend.api.config import settings

    engine = create_engine(f"sqlite:///{settings.db_path}")
    with engine.begin() as conn:
        _run(conn)
    engine.dispose()
