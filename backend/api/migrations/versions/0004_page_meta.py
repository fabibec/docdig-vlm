"""Page metadata: ``page.ringer`` / ``year`` / ``first_ring_no`` and the upload defaults ``batch.ringer`` / ``year``.

Pages of docs that are still in review get a ``meta_missing`` flag, so they can't be finished without metadata.
Docs that are already ``done`` (reviewed before this revision) are left as they are.

Revision ID: 0004
Revises: 0003
Create Date: 2026-11-30
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies of backend.api.flags.META_ROW / META_MISSING: a migration must not change when the code does.
META_ROW = 0
META_MISSING = "meta_missing"

_OPEN_FLAGS = "(SELECT count(*) FROM flag WHERE flag.doc_id = doc.id AND flag.resolved = 0)"


def upgrade() -> None:
    with op.batch_alter_table("batch") as batch_op:
        batch_op.add_column(sa.Column("ringer", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("year", sa.Integer(), nullable=True))
    with op.batch_alter_table("page") as batch_op:
        batch_op.add_column(sa.Column("ringer", sa.String(), nullable=True))
        batch_op.add_column(sa.Column("year", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("first_ring_no", sa.String(), nullable=True))

    op.execute(
        sa.text(
            'INSERT INTO flag (doc_id, page_num, row_idx, "column", source, severity, code, params, message, resolved) '
            "SELECT page.doc_id, page.num, :row, NULL, 'rule', 'error', :code, '{}', "
            "'Page metadata (ringer, year) is missing.', 0 "
            "FROM page JOIN doc ON doc.id = page.doc_id WHERE doc.status = 'review'"
        ).bindparams(row=META_ROW, code=META_MISSING)
    )
    op.execute(f"UPDATE doc SET open_flags = {_OPEN_FLAGS} WHERE status = 'review'")


def downgrade() -> None:
    op.execute(sa.text("DELETE FROM flag WHERE code = :code").bindparams(code=META_MISSING))
    op.execute(f"UPDATE doc SET open_flags = {_OPEN_FLAGS} WHERE status = 'review'")
    op.execute("UPDATE doc SET status = 'done' WHERE status = 'review' AND open_flags = 0")
    with op.batch_alter_table("page") as batch_op:
        batch_op.drop_column("first_ring_no")
        batch_op.drop_column("year")
        batch_op.drop_column("ringer")
    with op.batch_alter_table("batch") as batch_op:
        batch_op.drop_column("year")
        batch_op.drop_column("ringer")
