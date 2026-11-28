"""OpenAI Batch API mode: ``batch.processing_mode`` and the ``openai_batch_jobs`` table.

Existing batches become ``realtime`` (their behaviour so far).

Revision ID: 0002
Revises: 0001
Create Date: 2026-11-28
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002"
down_revision: str | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JOB_STATUS = sa.Enum(
    "validating",
    "in_progress",
    "finalizing",
    "cancelling",
    "completed",
    "failed",
    "expired",
    "cancelled",
    name="batchjobstatus",
)


def upgrade() -> None:
    with op.batch_alter_table("batch") as batch_op:
        batch_op.add_column(
            sa.Column(
                "processing_mode",
                sa.Enum("realtime", "batch", name="processingmode"),
                nullable=False,
                server_default="realtime",
            )
        )
    op.create_table(
        "openai_batch_jobs",
        sa.Column("openai_batch_id", sa.String(), primary_key=True),
        sa.Column("batch_id", sa.Integer(), sa.ForeignKey("batch.id"), nullable=False),
        sa.Column("input_file_id", sa.String(), nullable=False),
        sa.Column("output_file_id", sa.String(), nullable=True),
        sa.Column("error_file_id", sa.String(), nullable=True),
        sa.Column("status", JOB_STATUS, nullable=False),
        sa.Column("total_requests", sa.Integer(), nullable=False),
        sa.Column("completed_requests", sa.Integer(), nullable=False),
        sa.Column("failed_requests", sa.Integer(), nullable=False),
        sa.Column("custom_ids", sa.JSON(), nullable=True),
        sa.Column("page_errors", sa.JSON(), nullable=True),
        sa.Column("error", sa.String(), nullable=True),
        sa.Column("collected_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_openai_batch_jobs_batch_id", "openai_batch_jobs", ["batch_id"])
    op.create_index("ix_openai_batch_jobs_status", "openai_batch_jobs", ["status"])
    op.create_index("ix_openai_batch_jobs_collected_at", "openai_batch_jobs", ["collected_at"])


def downgrade() -> None:
    op.drop_table("openai_batch_jobs")
    with op.batch_alter_table("batch") as batch_op:
        batch_op.drop_column("processing_mode")
