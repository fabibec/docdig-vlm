import logging

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import selectinload
from sqlmodel import col, select
from sqlmodel.ext.asyncio.session import AsyncSession

from backend.api.db import get_session
from backend.api.enums import DocStatus
from backend.api.models import Batch, Doc, rel
from backend.api.queries import get_doc, review_stats
from backend.api.schemas import ReviewItem, ReviewQueue

log = logging.getLogger(__name__)

router = APIRouter(prefix="/review", tags=["review"])


@router.get("", response_model=ReviewQueue)
async def review_queue(
    batch: str | None = Query(None, description="batch slug"),
    doc: str | None = Query(None, description="doc slug"),
    session: AsyncSession = Depends(get_session),
):
    """Docs that need review: oldest batch first, then filename."""
    q = (
        select(Doc)
        .join(Batch)
        .where(Doc.status == DocStatus.review, col(Batch.deleted_at).is_(None))
        .options(selectinload(rel(Doc.batch)))
        .order_by(col(Batch.created_at), col(Batch.id), col(Doc.filename))
    )
    batch_id = doc_id = None
    if doc:
        d = await get_doc(session, doc)
        if not d or d.batch.deleted_at is not None:
            raise HTTPException(404, "doc not found")
        doc_id = d.id
        q = q.where(Doc.id == doc_id)
    elif batch:
        b = (await session.exec(select(Batch).where(Batch.slug == batch, col(Batch.deleted_at).is_(None)))).first()
        if not b:
            raise HTTPException(404, "batch not found")
        batch_id = b.id
        q = q.where(Doc.batch_id == batch_id)

    docs = (await session.exec(q)).all()
    files_left, flags_left = await review_stats(session, batch_id=batch_id, doc_id=doc_id)
    scope = "doc" if doc else "batch" if batch else "all"
    log.debug(
        "review queue (%s): %d docs, %d open flags",
        scope,
        len(docs),
        flags_left,
        extra={k: v for k, v in (("batch", batch), ("doc", doc)) if v},
    )
    return ReviewQueue(
        scope=scope,
        files_left=files_left,
        flags_left=flags_left,
        docs=[
            ReviewItem(
                slug=d.slug,
                batch_slug=d.batch.slug,
                batch_name=d.batch.name,
                filename=d.filename,
                open_flags=d.open_flags,
            )
            for d in docs
        ],
    )
