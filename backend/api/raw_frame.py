"""Where the cropped table lies on the original page: stored by the pipeline, backfilled for older pages.

Pages processed before migration 0003 have no ``raw_transform``. The rows route calls :func:`raw_frame`, which
re-runs the table detection on the stored raw image (CPU only, no LLM) into a temp dir and keeps the result
only if it reproduces the stored crop size, i.e. the geometry the rows were aligned to.
"""

import asyncio
import logging
import tempfile
from pathlib import Path

from sqlmodel.ext.asyncio.session import AsyncSession

from backend.api.enums import ArtifactState
from backend.api.models import Doc, Page, pk
from backend.api.processing import processor
from backend.api.schemas import RawFrame
from backend.api.storage import store
from backend.pipeline.steps.table_extractor import NoTableFound, TableExtractor

log = logging.getLogger(__name__)

SIZE_TOLERANCE = 2  # px: the recomputed crop must match the stored one this closely

# Pages whose backfill failed in this process; not retried until restart.
_failed: set[int] = set()

Transform = tuple[float, float, float, float, float, float]


def detect_raw_frame(raw_path: Path, width: int, height: int) -> tuple[Transform, tuple[int, int]] | None:
    """Re-detect the table on ``raw_path``; ``(transform, raw_size)`` if the crop is ``width`` x ``height``."""
    try:
        with tempfile.TemporaryDirectory(prefix="docdig-raw-frame-") as tmp:
            geom = TableExtractor.extract_printed_table(raw_path, Path(tmp))
    except (FileNotFoundError, NoTableFound):
        return None
    if geom.raw_transform is None or geom.raw_size is None:
        return None
    if abs(geom.width - width) > SIZE_TOLERANCE or abs(geom.height - height) > SIZE_TOLERANCE:
        return None
    return geom.raw_transform, geom.raw_size


def _out(page: Page) -> RawFrame | None:
    if page.raw_transform is None or page.raw_width is None or page.raw_height is None:
        return None
    a, b, c, d, e, f = page.raw_transform
    return RawFrame(width=page.raw_width, height=page.raw_height, transform=(a, b, c, d, e, f))


async def raw_frame(session: AsyncSession, doc: Doc, page: Page) -> RawFrame | None:
    """The page's raw frame; backfills and commits it on first access for pages from before migration 0003."""
    if page.raw_transform is not None or pk(page) in _failed:
        return _out(page)
    ctx = {"doc": doc.slug, "page": page.num}
    raw_path = store.artifact(doc.rel_dir, ArtifactState.raw, page.num, ".jpg")
    async with processor.cpu_semaphore:
        found = await asyncio.to_thread(detect_raw_frame, raw_path, page.width, page.height)
    if found is None:
        _failed.add(pk(page))
        log.info(
            "no raw frame for page %d of %s: table not found again or crop size differs", page.num, doc.slug, extra=ctx
        )
        return None
    (page.raw_transform, (page.raw_width, page.raw_height)) = list(found[0]), found[1]
    session.add(page)
    await session.commit()
    await session.refresh(page)
    log.info("backfilled raw frame for page %d of %s", page.num, doc.slug, extra=ctx)
    return _out(page)
