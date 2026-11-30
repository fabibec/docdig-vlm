"""Database tables (SQLModel). The DB stores only paths relative to the artifact root."""

from datetime import UTC, datetime
from typing import Any, cast

from sqlalchemy import JSON, Column, UniqueConstraint
from sqlalchemy.orm import QueryableAttribute
from sqlmodel import Field, Relationship, SQLModel

from backend.api.enums import BatchJobStatus, ColumnKey, DocStatus, FlagSource, ProcessingMode, Severity


def utcnow() -> datetime:
    return datetime.now(UTC)


class Batch(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    slug: str = Field(unique=True, index=True)
    name: str
    owner: str | None = None  # username once auth exists
    created_at: datetime = Field(default_factory=utcnow)
    deleted_at: datetime | None = Field(default=None, nullable=True, index=True)
    processing_mode: ProcessingMode = Field(
        default=ProcessingMode.realtime, sa_column_kwargs={"server_default": ProcessingMode.realtime.value}
    )
    # page metadata entered on upload; copied into every page of the batch when it is persisted
    ringer: str | None = None
    year: int | None = None
    first_ring_no: str | None = None

    docs: list["Doc"] = Relationship(back_populates="batch")


class Doc(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("batch_id", "filename"),)

    id: int | None = Field(default=None, primary_key=True)
    slug: str = Field(unique=True, index=True)
    batch_id: int = Field(foreign_key="batch.id", index=True)
    filename: str
    status: DocStatus = Field(default=DocStatus.queued, index=True)
    num_pages: int | None = None
    open_flags: int = 0  # denormalised for list views
    error: str | None = None
    total_cost: float | None = None  # LLM cost of the whole document (sum over pages)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)

    batch: Batch = Relationship(back_populates="docs")

    @property
    def rel_dir(self) -> str:
        """Artifact folder relative to the batches root."""
        return f"{self.batch.slug}/{self.slug}"


class Page(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("doc_id", "num"),)

    id: int | None = Field(default=None, primary_key=True)
    doc_id: int = Field(foreign_key="doc.id", index=True, ondelete="CASCADE")
    num: int
    width: int
    height: int
    col_bounds: list[int] = Field(default_factory=list, sa_column=Column(JSON))
    page_confidence: float | None = None
    estimated_cost: float | None = None
    # cropped -> raw pixels (SVG matrix a, b, c, d, e, f) and the raw image size; None for pages processed before
    # 0003 until the rows route backfills them (backend/api/raw_frame.py)
    raw_transform: list[float] | None = Field(default=None, sa_column=Column(JSON, nullable=True))
    raw_width: int | None = None
    raw_height: int | None = None
    # page metadata (set from the batch defaults or by the reviewer); ringer + year are required to finish a page
    ringer: str | None = None
    year: int | None = None
    first_ring_no: str | None = None  # newer forms only: "1. Ringnummer" box, bottom right

    @property
    def meta_complete(self) -> bool:
        return bool(self.ringer) and self.year is not None


class Row(SQLModel, table=True):
    __table_args__ = (UniqueConstraint("page_id", "idx"),)

    id: int | None = Field(default=None, primary_key=True)
    page_id: int = Field(foreign_key="page.id", index=True, ondelete="CASCADE")
    idx: int  # 1-based data row
    y0: int
    y1: int
    values: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))  # machine output
    corrections: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))  # human edits

    def effective(self) -> dict[str, str]:
        return {**self.values, **self.corrections}


class Flag(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    doc_id: int = Field(foreign_key="doc.id", index=True, ondelete="CASCADE")
    page_num: int
    row_idx: int
    column: ColumnKey | None = None
    source: FlagSource
    severity: Severity
    code: str | None = None
    params: dict = Field(default_factory=dict, sa_column=Column(JSON))
    message: str
    suggestion: str | None = None
    confidence: float | None = None
    resolved: bool = Field(default=False, index=True)


class OpenAIBatchJob(SQLModel, table=True):
    """One OpenAI Batch API job (one JSONL chunk) of a DocDig batch. Survives restarts: the poller resumes
    every job that is still active or whose results are not collected yet (``collected_at`` is null)."""

    __tablename__ = "openai_batch_jobs"  # type: ignore[assignment]

    openai_batch_id: str = Field(primary_key=True)
    batch_id: int = Field(foreign_key="batch.id", index=True)
    input_file_id: str
    output_file_id: str | None = None
    error_file_id: str | None = None
    status: BatchJobStatus = Field(default=BatchJobStatus.validating, index=True)
    total_requests: int = 0
    completed_requests: int = 0
    failed_requests: int = 0
    custom_ids: list[str] = Field(default_factory=list, sa_column=Column(JSON))  # requests in this chunk
    page_errors: dict[str, str] = Field(default_factory=dict, sa_column=Column(JSON))  # custom_id -> reason
    error: str | None = None  # job-level failure (OpenAI's errors, expiry)
    collected_at: datetime | None = Field(default=None, nullable=True, index=True)
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


def pk(obj: Batch | Doc | Page | Row | Flag) -> int:
    """Primary key of a stored row. SQLModel types ``id`` as optional because it is unset before the first flush."""
    if obj.id is None:
        raise ValueError(f"{type(obj).__name__} has no id yet: flush the session first")
    return obj.id


def rel(attr: object) -> QueryableAttribute[Any]:
    """A relationship for loader options (``selectinload(rel(Doc.batch))``).

    SQLModel types ``Doc.batch`` as the related model, SQLAlchemy's loaders need the mapped attribute it really is.
    """
    return cast(QueryableAttribute[Any], attr)
