"""Request/response models of the HTTP API and the WebSocket events.

The frontend mirrors these by hand in frontend/src/app/core/api/api.types.ts
(reference: /openapi.json). Overview tables: docs/backend.md.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, BeforeValidator, Field, StringConstraints

from backend.api.enums import ArtifactState, BatchJobStatus, ColumnKey, DocStatus, FlagSource, ProcessingMode, Severity

MIN_YEAR = 1900


def check_year(year: int) -> int:
    """Ringing year: from MIN_YEAR up to the current year (forms are filled in, not planned)."""
    if not MIN_YEAR <= year <= date.today().year:
        raise ValueError(f"year must be between {MIN_YEAR} and {date.today().year}")
    return year


def _blank_to_none(v: object) -> object:
    return None if isinstance(v, str) and not v.strip() else v


Ringer = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
Year = Annotated[int, AfterValidator(check_year)]
FirstRingNo = Annotated[
    Annotated[str, StringConstraints(strip_whitespace=True, max_length=40)] | None, BeforeValidator(_blank_to_none)
]


class Paginated[T](BaseModel):
    items: list[T]
    total: int
    page: int
    size: int


class StatusCounts(BaseModel):
    queued: int = 0
    processing: int = 0
    review: int = 0
    done: int = 0
    error: int = 0


class BatchJobOut(BaseModel):
    """One OpenAI Batch API job of a batch (a chunk of up to LLM_BATCH_MAX_BYTES / LLM_BATCH_MAX_REQUESTS pages)."""

    status: BatchJobStatus
    total_requests: int = Field(description="pages in this job")
    completed_requests: int
    failed_requests: int
    error: str | None = None
    created_at: datetime
    updated_at: datetime


class BatchOut(BaseModel):
    slug: str
    name: str
    created_at: datetime
    num_docs: int
    counts: StatusCounts
    open_flags: int
    processing_mode: ProcessingMode = ProcessingMode.realtime
    batch_jobs: list[BatchJobOut] = Field(default_factory=list, description="OpenAI Batch API jobs, oldest first")


class DocOut(BaseModel):
    slug: str
    batch_slug: str
    filename: str
    status: DocStatus
    num_pages: int | None
    open_flags: int
    error: str | None
    total_cost: float | None = None
    processing_mode: ProcessingMode = ProcessingMode.realtime
    updated_at: datetime


class BatchUpdate(BaseModel):
    name: str = Field(min_length=1, max_length=120)


class DocUpdate(BaseModel):
    filename: str = Field(min_length=1, max_length=255)


class PageInfo(BaseModel):
    num: int
    open_flags: int
    page_confidence: float | None


class DocDetail(DocOut):
    batch_name: str
    pages: list[PageInfo]
    artifact_url: str = Field(
        description="Template, replace {state} and {num}: /api/docs/<slug>/artifacts/{state}/page/{num}"
    )


class RowOut(BaseModel):
    idx: int = Field(description="1-based data row")
    y0: int
    y1: int
    values: dict[ColumnKey, str] = Field(description="effective values (machine + corrections)")
    corrected: list[ColumnKey]


class RawFrame(BaseModel):
    """Where the cropped table lies on the original page image."""

    width: int = Field(description="raw image width (overlay viewBox)")
    height: int
    transform: tuple[float, float, float, float, float, float] = Field(
        description="cropped -> raw pixels as an SVG matrix (a, b, c, d, e, f)"
    )


class PageMeta(BaseModel):
    """Metadata of one form page. ``ringer`` and ``year`` are required before the page can be finished."""

    ringer: str | None = None
    year: int | None = None
    first_ring_no: str | None = Field(None, description="newer forms: first ring number (box at the bottom right)")


class PageMetaUpdate(BaseModel):
    ringer: Ringer
    year: Year
    first_ring_no: FirstRingNo = None


class PageRows(BaseModel):
    num: int
    width: int = Field(description="cropped image width (overlay viewBox)")
    height: int
    columns: list[ColumnKey]
    column_x: dict[ColumnKey, tuple[int, int]] = Field(
        description="x0, x1 of every column in the cropped image; cell = column_x[c] × (y0, y1)"
    )
    rows: list[RowOut]
    raw: RawFrame | None = Field(None, description="None if the table could not be located on the original page")
    meta: PageMeta = Field(default_factory=PageMeta)


class FlagOut(BaseModel):
    id: int
    page: int
    row: int
    column: ColumnKey | None
    source: FlagSource
    severity: Severity
    code: str | None = Field(description="rule flags: i18n key, translated by the frontend")
    params: dict[str, str | float]
    message: str
    suggestion: str | None
    confidence: float | None
    resolved: bool


class RowUpdate(BaseModel):
    values: dict[ColumnKey, str] = Field(
        default_factory=dict, description="changed cells only; empty = accept machine values"
    )


class PageUpdate(BaseModel):
    rows: dict[int, dict[ColumnKey, str]] = Field(
        default_factory=dict,
        description="1-based row idx -> changed cell values; resolves all open row flags on the page. "
        "409 while the page metadata (ringer, year) is missing",
    )


class ResolveOut(BaseModel):
    doc: DocOut
    resolved_flag_ids: list[int]


class FlagCreate(BaseModel):
    """A reviewer annotation (stored as a flag with source=user)."""

    page: int
    row: int = Field(description="1-based data row")
    column: ColumnKey | None = Field(None, description="null = whole row")
    message: str = Field(min_length=1, max_length=2000)
    severity: Severity = Severity.warning


class FlagIds(BaseModel):
    ids: list[int] = Field(min_length=1)


class FlagChangeOut(BaseModel):
    """Result of creating / deleting / reopening flags: the updated doc and the affected flags."""

    doc: DocOut
    flags: list[FlagOut] = Field(description="created or reopened flags; empty on delete")


class DuplicateFiles(BaseModel):
    detail: Literal["duplicate_files"] = "duplicate_files"
    filenames: list[str]


class ReviewItem(BaseModel):
    slug: str
    batch_slug: str
    batch_name: str
    filename: str
    open_flags: int


class ReviewQueue(BaseModel):
    scope: Literal["all", "batch", "doc"]
    files_left: int
    flags_left: int
    docs: list[ReviewItem] = Field(description="oldest batch first, then filename")


class Health(BaseModel):
    status: Literal["ok"] = "ok"


# ---------- WebSocket (server -> client) ----------


class Progress(BaseModel):
    step: ArtifactState
    page: int
    pages: int


class DocEvent(BaseModel):
    type: Literal["doc.status"] = "doc.status"
    doc: DocOut
    progress: Progress | None = None


class BatchEvent(BaseModel):
    type: Literal["batch.created", "batch.updated", "batch.deleted"]
    batch: BatchOut


class ReviewEvent(BaseModel):
    type: Literal["review.pending"] = "review.pending"
    files_left: int
    flags_left: int


ServerEvent = Annotated[DocEvent | BatchEvent | ReviewEvent, Field(discriminator="type")]


class ServerEventEnvelope(BaseModel):
    """Only used to publish the WS event schema in OpenAPI (GET /api/ws/schema)."""

    event: ServerEvent
