"""Raw frame of a page: ``page.raw_transform`` (cropped -> raw pixels) and ``raw_width`` / ``raw_height``.

Existing pages get NULL; the rows route backfills them from the stored raw image on first access.

Revision ID: 0003
Revises: 0002
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("page") as batch_op:
        batch_op.add_column(sa.Column("raw_transform", sa.JSON(), nullable=True))
        batch_op.add_column(sa.Column("raw_width", sa.Integer(), nullable=True))
        batch_op.add_column(sa.Column("raw_height", sa.Integer(), nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("page") as batch_op:
        batch_op.drop_column("raw_height")
        batch_op.drop_column("raw_width")
        batch_op.drop_column("raw_transform")
