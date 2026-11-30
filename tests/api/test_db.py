"""backend/api/db.py + backend/api/migrations: Alembic migrations (fresh and pre-Alembic DBs), pragmas, init_db."""

import asyncio

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import create_engine, event, inspect
from sqlalchemy.ext.asyncio import create_async_engine
from sqlmodel import SQLModel

import backend.api.db as api_db
from backend.api.config import Settings
from backend.api.db import downgrade, head_revision, upgrade


@pytest.fixture
def sqlite(tmp_path):
    """A sync SQLite engine on a fresh file, disposed afterwards."""
    engine = create_engine(f"sqlite:///{tmp_path / 'test.db'}")
    yield engine
    engine.dispose()


@pytest.fixture
def old_db(sqlite):
    """A DB from before Alembic: created by create_all() before deleted_at / total_cost / estimated_cost existed
    (the shape the old ``_migrate_columns`` patched up), without an ``alembic_version`` table."""
    engine = sqlite
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE batch (id INTEGER NOT NULL PRIMARY KEY, slug VARCHAR NOT NULL, name VARCHAR NOT NULL, "
            "owner VARCHAR, created_at DATETIME NOT NULL)"
        )
        conn.exec_driver_sql("CREATE UNIQUE INDEX ix_batch_slug ON batch (slug)")
        conn.exec_driver_sql(
            "CREATE TABLE doc (id INTEGER NOT NULL PRIMARY KEY, slug VARCHAR NOT NULL, batch_id INTEGER NOT NULL "
            "REFERENCES batch (id), filename VARCHAR NOT NULL, status VARCHAR(10) NOT NULL, num_pages INTEGER, "
            "open_flags INTEGER NOT NULL, error VARCHAR, cost_per_page FLOAT, created_at DATETIME NOT NULL, "
            "updated_at DATETIME NOT NULL, UNIQUE (batch_id, filename))"
        )
        conn.exec_driver_sql(
            "CREATE TABLE page (id INTEGER NOT NULL PRIMARY KEY, doc_id INTEGER NOT NULL, num INTEGER NOT NULL, "
            "width INTEGER NOT NULL, height INTEGER NOT NULL, col_bounds JSON, page_confidence FLOAT)"
        )
        conn.exec_driver_sql("INSERT INTO batch VALUES (1, 'b', 'B', NULL, '2026-01-01 00:00:00')")
        for i, n, cpp in ((1, 4, 0.25), (2, None, 0.5), (3, 2, None)):
            conn.exec_driver_sql(
                "INSERT INTO doc (id, slug, batch_id, filename, status, num_pages, open_flags, cost_per_page, "
                "created_at, updated_at) VALUES (?, ?, 1, ?, 'done', ?, 0, ?, '2026-01-01', '2026-01-01')",
                (i, f"d{i}", f"{i}.pdf", n, cpp),
            )
    return engine


def _columns(engine, table):
    return {c["name"] for c in inspect(engine).get_columns(table)}


def _upgrade(engine, revision="head"):
    with engine.begin() as conn:
        upgrade(conn, revision)


def _version(engine) -> str | None:
    with engine.connect() as conn:
        return MigrationContext.configure(conn).get_current_revision()


def test_fresh_db_migrates_to_head_and_matches_the_models(sqlite):
    _upgrade(sqlite)

    assert _version(sqlite) == head_revision()
    assert {"batch", "doc", "page", "row", "flag", "openai_batch_jobs"} <= set(inspect(sqlite).get_table_names())
    with sqlite.connect() as conn:
        diff = compare_metadata(MigrationContext.configure(conn, opts={"compare_type": True}), SQLModel.metadata)
    assert diff == [], "models.py and the migrations differ: add a migration (see docs/backend.md)"


def test_pre_alembic_db_is_adopted_and_backfilled(old_db):
    _upgrade(old_db)

    assert _version(old_db) == head_revision()
    assert {"deleted_at", "processing_mode"} <= _columns(old_db, "batch")
    assert "total_cost" in _columns(old_db, "doc")
    assert "estimated_cost" in _columns(old_db, "page")
    assert {"row", "flag", "openai_batch_jobs"} <= set(inspect(old_db).get_table_names())
    with old_db.connect() as conn:
        costs = conn.exec_driver_sql("SELECT id, total_cost FROM doc ORDER BY id").fetchall()
        mode = conn.exec_driver_sql("SELECT processing_mode FROM batch").scalar()
    assert costs == [(1, 1.0), (2, None), (3, None)]  # from the old per-page average
    assert mode == "realtime"  # existing batches keep the old behaviour


def test_pre_alembic_db_missing_a_required_column_fails_clearly(sqlite):
    with sqlite.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE batch (id INTEGER PRIMARY KEY, slug TEXT)")  # no name / created_at
    with pytest.raises(RuntimeError, match=r"batch\.name is missing"):
        _upgrade(sqlite)


def test_upgrade_is_idempotent(old_db):
    _upgrade(old_db)
    with old_db.begin() as conn:
        conn.exec_driver_sql("UPDATE doc SET total_cost = 9 WHERE id = 1")
    _upgrade(old_db)  # already at head: nothing runs, no re-backfill
    with old_db.connect() as conn:
        assert conn.exec_driver_sql("SELECT total_cost FROM doc WHERE id = 1").scalar() == 9


def test_batch_api_migration_keeps_existing_rows_and_can_be_downgraded(sqlite):
    _upgrade(sqlite, "0001")
    with sqlite.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO batch (id, slug, name, created_at) VALUES (1, 'b', 'B', '2026-01-01 00:00:00')"
        )
    assert "processing_mode" not in _columns(sqlite, "batch")

    _upgrade(sqlite)
    with sqlite.connect() as conn:
        assert conn.exec_driver_sql("SELECT slug, processing_mode FROM batch").fetchall() == [("b", "realtime")]

    with sqlite.begin() as conn:
        downgrade(conn, "0001")
    assert "processing_mode" not in _columns(sqlite, "batch")
    assert "openai_batch_jobs" not in inspect(sqlite).get_table_names()
    with sqlite.connect() as conn:
        assert conn.exec_driver_sql("SELECT slug FROM batch").scalar() == "b"


def test_page_meta_migration_flags_pages_of_docs_in_review_only(sqlite):
    _upgrade(sqlite, "0003")
    with sqlite.begin() as conn:
        conn.exec_driver_sql("INSERT INTO batch (id, slug, name, created_at) VALUES (1, 'b', 'B', '2026-01-01')")
        for i, status, flags in ((1, "review", 1), (2, "done", 0)):
            conn.exec_driver_sql(
                "INSERT INTO doc (id, slug, batch_id, filename, status, open_flags, created_at, updated_at) "
                "VALUES (?, ?, 1, ?, ?, ?, '2026-01-01', '2026-01-01')",
                (i, f"d{i}", f"{i}.pdf", status, flags),
            )
            for num in (1, 2):
                conn.exec_driver_sql("INSERT INTO page (doc_id, num, width, height) VALUES (?, ?, 10, 10)", (i, num))
        conn.exec_driver_sql(
            "INSERT INTO flag (doc_id, page_num, row_idx, source, severity, params, message, resolved) "
            "VALUES (1, 1, 3, 'rule', 'error', '{}', 'x', 0)"
        )

    _upgrade(sqlite)
    with sqlite.connect() as conn:
        meta = conn.exec_driver_sql("SELECT doc_id, page_num, row_idx FROM flag WHERE code = 'meta_missing'")
        assert sorted(meta.fetchall()) == [(1, 1, 0), (1, 2, 0)]
        docs = conn.exec_driver_sql("SELECT id, status, open_flags FROM doc ORDER BY id").fetchall()
        assert docs == [(1, "review", 3), (2, "done", 0)]
    assert {"ringer", "year", "first_ring_no"} <= _columns(sqlite, "page")

    with sqlite.begin() as conn:
        downgrade(conn, "0003")
    assert "ringer" not in _columns(sqlite, "page")
    assert {"ringer", "first_ring_no"}.isdisjoint(_columns(sqlite, "batch"))
    with sqlite.connect() as conn:
        assert conn.exec_driver_sql("SELECT id, status, open_flags FROM doc ORDER BY id").fetchall() == [
            (1, "review", 1),
            (2, "done", 0),
        ]


def test_batch_first_ring_no_migration_upgrades_a_db_already_at_0004(sqlite):
    _upgrade(sqlite, "0004")
    with sqlite.begin() as conn:
        conn.exec_driver_sql(
            "INSERT INTO batch (id, slug, name, created_at, ringer, year) VALUES (1, 'b', 'B', '2026-01-01', 'A', 1977)"
        )
    assert "first_ring_no" not in _columns(sqlite, "batch")

    _upgrade(sqlite)
    with sqlite.connect() as conn:
        assert conn.exec_driver_sql("SELECT ringer, year, first_ring_no FROM batch").fetchall() == [("A", 1977, None)]

    with sqlite.begin() as conn:
        downgrade(conn, "0004")
    assert "first_ring_no" not in _columns(sqlite, "batch")


def test_init_db_creates_schema_and_folders(tmp_path, monkeypatch):
    """Runs the real init_db() + engine (WAL pragmas) against a fresh data dir."""
    data = tmp_path / "data"
    test_settings = Settings(data_dir=data, db_path=data / "state" / "app.db")  # ignore WEB_DB_PATH
    monkeypatch.setattr(api_db, "settings", test_settings)
    engine = create_async_engine(f"sqlite+aiosqlite:///{test_settings.db_path}")
    event.listen(engine.sync_engine, "connect", api_db._sqlite_pragmas)
    monkeypatch.setattr(api_db, "engine", engine)

    async def go():
        await api_db.init_db()
        await api_db.init_db()  # restart on an existing DB
        async with engine.connect() as conn:
            mode = (await conn.exec_driver_sql("PRAGMA journal_mode")).scalar()
            fks = (await conn.exec_driver_sql("PRAGMA foreign_keys")).scalar()
            tables = await conn.run_sync(lambda c: inspect(c).get_table_names())
        await engine.dispose()
        return mode, fks, tables

    mode, fks, tables = asyncio.run(go())

    assert test_settings.db_path == (tmp_path / "data" / "state" / "app.db").resolve()
    assert test_settings.db_path.is_file()
    assert test_settings.batches_dir.is_dir()
    assert mode == "wal"
    assert fks == 1
    assert {"batch", "doc", "page", "row", "flag", "openai_batch_jobs", "alembic_version"} <= set(tables)
