"""Baseline: the schema before the Batch API (batch, doc, page, row, flag).

A fresh DB gets every table. A DB from before Alembic (``create_all`` plus the old ``_migrate_columns``) is
adopted: existing tables stay, columns and indexes that were added later are created if missing
(``batch.deleted_at``, ``doc.total_cost`` incl. the backfill from ``cost_per_page``, ``page.estimated_cost``).

The tables are defined here (frozen), not imported from ``models.py``, so later model changes can't alter
what this revision does.

Revision ID: 0001
Revises:
Create Date: 2026-11-28
"""

import logging
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

log = logging.getLogger("backend.api.migrations")

_meta = sa.MetaData()

DOC_STATUS = sa.Enum("queued", "processing", "review", "done", "error", name="docstatus")
COLUMN_KEY = sa.Enum(
    "ring_no",
    "species",
    "sex",
    "age",
    "date",
    "time",
    "wing_length_mm",
    "weight_g",
    "additional_remark",
    name="columnkey",
)

TABLES = [
    sa.Table(
        "batch",
        _meta,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("owner", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(), nullable=True),
        sa.Index("ix_batch_slug", "slug", unique=True),
        sa.Index("ix_batch_deleted_at", "deleted_at"),
    ),
    sa.Table(
        "doc",
        _meta,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("slug", sa.String(), nullable=False),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("batch.id"), nullable=False),
        sa.Column("filename", sa.String(), nullable=False),
        sa.Column("status", DOC_STATUS, nullable=False),
        sa.Column("num_pages", sa.Integer(), nullable=True),
        sa.Column("open_flags", sa.Integer(), nullable=False),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("total_cost", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("batch_id", "filename"),
        sa.Index("ix_doc_batch_id", "batch_id"),
        sa.Index("ix_doc_slug", "slug", unique=True),
        sa.Index("ix_doc_status", "status"),
    ),
    sa.Table(
        "page",
        _meta,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("doc_id", sa.Integer(), sa.ForeignKey("doc.id", ondelete="CASCADE"), nullable=False),
        sa.Column("num", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("col_bounds", sa.JSON(), nullable=True),
        sa.Column("page_confidence", sa.Float(), nullable=True),
        sa.Column("estimated_cost", sa.Float(), nullable=True),
        sa.UniqueConstraint("doc_id", "num"),
        sa.Index("ix_page_doc_id", "doc_id"),
    ),
    sa.Table(
        "row",
        _meta,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("page_id", sa.Integer(), sa.ForeignKey("page.id", ondelete="CASCADE"), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("y0", sa.Integer(), nullable=False),
        sa.Column("y1", sa.Integer(), nullable=False),
        sa.Column("values", sa.JSON(), nullable=True),
        sa.Column("corrections", sa.JSON(), nullable=True),
        sa.UniqueConstraint("page_id", "idx"),
        sa.Index("ix_row_page_id", "page_id"),
    ),
    sa.Table(
        "flag",
        _meta,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("doc_id", sa.Integer(), sa.ForeignKey("doc.id", ondelete="CASCADE"), nullable=False),
        sa.Column("page_num", sa.Integer(), nullable=False),
        sa.Column("row_idx", sa.Integer(), nullable=False),
        sa.Column("column", COLUMN_KEY, nullable=True),
        sa.Column("source", sa.Enum("llm", "rule", "user", name="flagsource"), nullable=False),
        sa.Column("severity", sa.Enum("error", "warning", name="severity"), nullable=False),
        sa.Column("code", sa.String(), nullable=True),
        sa.Column("params", sa.JSON(), nullable=True),
        sa.Column("message", sa.String(), nullable=False),
        sa.Column("suggestion", sa.String(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("resolved", sa.Boolean(), nullable=False),
        sa.Index("ix_flag_doc_id", "doc_id"),
        sa.Index("ix_flag_resolved", "resolved"),
    ),
]


def _adopt(table: sa.Table, inspector) -> list[str]:
    """Add the columns and indexes of ``table`` that an existing pre-Alembic table lacks. Returns added columns."""
    have = {c["name"] for c in inspector.get_columns(table.name)}
    added = []
    for column in table.columns:
        if column.name in have:
            continue
        if not column.nullable:
            raise RuntimeError(
                f"cannot adopt the existing database: {table.name}.{column.name} is missing and required"
            )
        op.add_column(table.name, sa.Column(column.name, column.type, nullable=True))
        added.append(column.name)
    indexes = {i["name"] for i in inspector.get_indexes(table.name)}
    for index in table.indexes:
        if index.name not in indexes:
            op.create_index(index.name, table.name, [c.name for c in index.columns], unique=index.unique)
    return added


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    existing = set(inspector.get_table_names())
    for table in TABLES:
        if table.name not in existing:
            table.create(bind)
            continue
        added = _adopt(table, inspector)
        for column in added:
            log.info(
                "db migration: added column %s.%s", table.name, column, extra={"table": table.name, "column": column}
            )
        if (
            table.name == "doc"
            and "total_cost" in added
            and "cost_per_page" in {c["name"] for c in inspector.get_columns("doc")}
        ):
            res = bind.exec_driver_sql(
                "UPDATE doc SET total_cost = cost_per_page * num_pages "
                "WHERE cost_per_page IS NOT NULL AND num_pages IS NOT NULL"
            )
            log.info("db migration: backfilled doc.total_cost for %d docs", res.rowcount, extra={"table": "doc"})


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table.name)
