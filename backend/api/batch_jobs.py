"""OpenAI Batch API mode of the web app (``Batch.processing_mode == "batch"``).

Lifecycle:
1. Every doc runs ``raw`` + ``cropped`` right away (``Processor``, CPU semaphore) and is then *ready*.
2. Once no doc of the batch is still waiting for or running its local steps, all ready docs are submitted:
   one JSONL line per cropped page (``custom_id`` ``<batch id>:<doc id>:p<NNN>``), split into chunks of at most
   ``LLM_BATCH_MAX_BYTES`` / ``LLM_BATCH_MAX_REQUESTS``, one OpenAI job (``openai_batch_jobs`` row) per chunk.
3. The poller checks every job that is not collected yet every ``LLM_BATCH_POLL_INTERVAL_SECONDS`` (also right
   after a restart), stores status + request counts and broadcasts ``batch.updated``.
4. A finished job (completed, or failed/expired/cancelled with partial output) is collected: every output line
   is parsed, post-processed and written to ``processed/``; failed lines become per-page errors. A doc is
   persisted once every job holding one of its pages is collected. Remote files are deleted afterwards.

Docs of a batch in flight stay ``processing``; the per-job progress is in ``BatchOut.batch_jobs``.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sqlmodel import col, select

from backend.api.db import SessionLocal
from backend.api.enums import BatchJobStatus, DocStatus
from backend.api.hub import hub
from backend.api.models import Batch, Doc, OpenAIBatchJob, pk
from backend.api.queries import batch_outs, load_doc
from backend.api.schemas import BatchEvent
from backend.api.storage import store
from backend.pipeline import PipelineTask
from backend.pipeline.batch_api import (
    BatchApi,
    BatchApiError,
    BatchExtractor,
    BatchJob,
    InvalidCustomId,
    RequestTooLarge,
    make_custom_id,
    parse_custom_id,
    parse_output,
    store_line,
    write_chunks,
)
from backend.pipeline.llm_request import dumps_line
from backend.pipeline.models.pipeline_parts import collect_result, page_stem
from backend.pipeline.settings import settings as pipeline_settings
from backend.pipeline.steps import LlmExtractor

if TYPE_CHECKING:
    from backend.api.processing import Processor

log = logging.getLogger(__name__)


class BatchModeUnavailable(BatchApiError):
    """The pipeline has no LLM step that can build Batch API requests."""


def doc_id_of(custom_id: str) -> int | None:
    try:
        return int(parse_custom_id(custom_id).doc)
    except (InvalidCustomId, ValueError):
        return None


class BatchJobManager:
    def __init__(self, processor: Processor):
        self.processor = processor
        self._ready: dict[int, set[int]] = {}  # DocDig batch id -> doc ids cropped and waiting for submission
        self.api_override: BatchApi | None = None  # tests inject a client for the fake server
        self._batch_extractor: LlmExtractor | None = None  # only with LLM_BATCH_* overrides

    # ---------- configuration ----------

    def extractor(self) -> BatchExtractor:
        """Builds and parses the batch requests. With ``LLM_BATCH_*`` set: an own ``LlmExtractor`` on
        ``settings.llm_batch``; otherwise the pipeline's LLM step (same endpoint, model and client)."""
        pipeline = self.processor._pipeline
        step = next((s for s in (pipeline.steps if pipeline else []) if isinstance(s, BatchExtractor)), None)
        if step is None:
            raise BatchModeUnavailable("the pipeline has no LLM step for the Batch API")
        if not pipeline_settings.has_batch_overrides:
            return step
        if self._batch_extractor is None:
            extractor = LlmExtractor(pipeline_settings.llm_batch)
            extractor.setup()
            self._batch_extractor = extractor
            log.info(
                "Batch API uses its own LLM settings (model %s, host %s)",
                extractor.model,
                pipeline_settings.llm_batch.base_url.host,
                extra={"model": extractor.model},
            )
        return self._batch_extractor

    async def aclose(self) -> None:
        if self._batch_extractor is not None:
            extractor, self._batch_extractor = self._batch_extractor, None
            await extractor.aclose()

    def api(self) -> BatchApi:
        return self.api_override or BatchApi(self.extractor().client)

    # ---------- submission ----------

    async def doc_ready(self, batch_id: int, doc_id: int) -> None:
        self._ready.setdefault(batch_id, set()).add(doc_id)
        await self.maybe_submit(batch_id)

    async def maybe_submit(self, batch_id: int) -> None:
        """Submit the ready docs of ``batch_id`` once no other doc of it still runs its local steps."""
        async with self.processor.submit_lock:
            ready = self._ready.get(batch_id)
            if not ready:
                return
            async with SessionLocal() as session:
                open_docs = set(
                    (
                        await session.exec(
                            select(Doc.id).where(
                                Doc.batch_id == batch_id,
                                col(Doc.status).in_([DocStatus.queued, DocStatus.processing]),
                            )
                        )
                    ).all()
                )
                in_jobs = await self._docs_in_open_jobs(session, batch_id)
            if open_docs - in_jobs - ready:
                return  # still rendering / cropping other docs of this batch
            docs = sorted(ready & open_docs)
            del self._ready[batch_id]
            if docs:
                await self._submit(batch_id, docs)

    async def _docs_in_open_jobs(self, session, batch_id: int | None = None) -> set[int]:
        q = select(OpenAIBatchJob.custom_ids).where(col(OpenAIBatchJob.collected_at).is_(None))
        if batch_id is not None:
            q = q.where(OpenAIBatchJob.batch_id == batch_id)
        return {d for ids in (await session.exec(q)).all() for cid in ids if (d := doc_id_of(cid)) is not None}

    async def _submit(self, batch_id: int, doc_ids: list[int]) -> None:
        async with SessionLocal() as session:
            batch = await session.get(Batch, batch_id)
            assert batch is not None
            slug = batch.slug
            if batch.deleted_at is not None:
                log.info("batch %s was deleted before submission", slug, extra={"batch": slug})
                return
            docs = [await load_doc(session, d) for d in doc_ids]
        ctx = {"batch": slug, "batch_id": batch_id}
        try:
            extractor = self.extractor()
            api = self.api()
        except BatchApiError as e:
            for d in doc_ids:
                await self.processor._fail(d, e)
            return

        images: dict[str, Path] = {}
        for doc in docs:
            task = _task(doc)
            nums = [
                n
                for n in task.page_nums("cropped")
                if (task.step_dir("cropped") / f"{page_stem(n)}.geom.json").exists()
            ]
            if not nums:
                await self.processor._persist(pk(doc), collect_result(task))  # -> error: no page produced a result
            for n in nums:
                images[make_custom_id(batch_id, pk(doc), n)] = task.step_dir("cropped") / f"{page_stem(n)}.jpg"
        if not images:
            return

        def lines() -> Iterator[tuple[str, bytes]]:
            for cid, image in images.items():
                yield cid, dumps_line(cid, extractor.request_body(image))

        with tempfile.TemporaryDirectory(prefix="docdig-batch-") as tmp:
            try:
                chunks = await asyncio.to_thread(
                    write_chunks,
                    lines(),
                    Path(tmp),
                    pipeline_settings.batch.max_bytes,
                    pipeline_settings.batch.max_requests,
                )
            except (RequestTooLarge, OSError) as e:
                log.warning("could not build Batch API input for batch %s: %s", slug, e, extra=ctx)
                for d in doc_ids:
                    await self.processor._fail(d, e)
                return
            for chunk in chunks:
                try:
                    job = await api.submit(chunk.path, {"docdig_batch": slug})
                except BatchApiError as e:
                    log.warning("Batch API submission for batch %s failed: %s", slug, e, extra=ctx)
                    for d in sorted({d for c in chunk.custom_ids if (d := doc_id_of(c)) is not None}):
                        await self.processor._fail(d, e)
                    continue
                async with SessionLocal() as session:
                    session.add(
                        OpenAIBatchJob(
                            openai_batch_id=job.id,
                            batch_id=batch_id,
                            input_file_id=job.input_file_id,
                            status=_status(job.status),
                            total_requests=job.total or len(chunk.custom_ids),
                            custom_ids=chunk.custom_ids,
                        )
                    )
                    await session.commit()
                    await self._broadcast(session, batch_id)
                log.info(
                    "submitted Batch API job %s for batch %s: %d page(s), %.1f MB",
                    job.id,
                    slug,
                    len(chunk.custom_ids),
                    chunk.size / (1024 * 1024),
                    extra={**ctx, "job": job.id, "pages": len(chunk.custom_ids), "bytes": chunk.size},
                )

    # ---------- polling ----------

    async def run_poller(self) -> None:
        interval = pipeline_settings.batch.poll_interval_seconds
        while True:
            try:
                await self.poll_once()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Batch API poll failed")
            await asyncio.sleep(interval)

    async def poll_once(self) -> None:
        """Refresh every job that is not collected yet and collect the finished ones."""
        async with SessionLocal() as session:
            ids = (
                await session.exec(
                    select(OpenAIBatchJob.openai_batch_id)
                    .where(col(OpenAIBatchJob.collected_at).is_(None))
                    .order_by(col(OpenAIBatchJob.created_at))
                )
            ).all()
        for job_id in ids:
            try:
                await self._poll_job(job_id)
            except BatchApiError as e:
                log.warning("Batch API job %s: %s (retrying next poll)", job_id, e, extra={"job": job_id})

    async def _poll_job(self, job_id: str) -> None:
        async with SessionLocal() as session:
            job = await session.get(OpenAIBatchJob, job_id)
            assert job is not None
            if job.status.active:
                remote = await self.api().retrieve(job_id)
                if _apply(job, remote):
                    await session.commit()
                    await self._broadcast(session, job.batch_id)
                    log.info(
                        "Batch API job %s: %s, %d/%d done, %d failed",
                        job_id,
                        job.status.value,
                        job.completed_requests,
                        job.total_requests,
                        job.failed_requests,
                        extra={"job": job_id, "status": job.status.value},
                    )
            if job.status.active:
                return
        await self._collect(job_id)

    async def _collect(self, job_id: str) -> None:
        async with SessionLocal() as session:
            job = await session.get(OpenAIBatchJob, job_id)
            assert job is not None
            batch = await session.get(Batch, job.batch_id)
            assert batch is not None
            deleted = batch.deleted_at is not None
            ctx = {"batch": batch.slug, "job": job_id}
            api = self.api()
            page_errors = dict(job.page_errors)
            doc_ids = sorted({d for c in job.custom_ids if (d := doc_id_of(c)) is not None})
            if not deleted:
                docs = {pk(d): d for d in [await load_doc(session, i) for i in doc_ids]}
                extractor = self.extractor()
                wanted, seen = set(job.custom_ids), set()
                for text in await api.results(_remote(job)):
                    results, bad = parse_output(text, ctx)
                    if bad:
                        log.warning("job %s: %d unreadable output line(s) skipped", job_id, bad, extra=ctx)
                    for line in results:
                        cid = str(line.custom_id)
                        if cid not in wanted or cid in seen:
                            log.warning("job %s: ignoring unexpected custom_id %s", job_id, cid, extra=ctx)
                            continue
                        seen.add(cid)
                        task = _task(docs[int(line.custom_id.doc)])
                        ctx_page = {**ctx, "doc": docs[int(line.custom_id.doc)].slug, "page": line.custom_id.page}
                        if err := await asyncio.to_thread(store_line, extractor, task, line, ctx_page):
                            page_errors[cid] = err
                reason = job.error or f"job {job.status.value}"
                for cid in wanted - seen:
                    page_errors.setdefault(cid, f"no result ({reason})")
                job.page_errors = page_errors
                await session.commit()  # results are on disk; a crash from here on re-collects (idempotent)

            for doc_id in [] if deleted else doc_ids:
                await self._persist_doc(doc_id, exclude_job=job_id)
            job.collected_at = job.updated_at = datetime.now(UTC)
            await session.commit()
            remote = _remote(job)
            await self._broadcast(session, job.batch_id)
        log.info(
            "collected Batch API job %s: %d page(s) failed%s",
            job_id,
            len(page_errors),
            " (batch deleted, results dropped)" if deleted else "",
            extra={**ctx, "failed_pages": len(page_errors)},
        )
        await api.cleanup(remote)  # best effort: delete the remote input, output and error file

    async def _persist_doc(self, doc_id: int, exclude_job: str) -> None:
        """Persist ``doc_id`` if no other uncollected job still holds one of its pages."""
        async with SessionLocal() as session:
            open_jobs = (
                await session.exec(
                    select(OpenAIBatchJob).where(
                        col(OpenAIBatchJob.collected_at).is_(None), OpenAIBatchJob.openai_batch_id != exclude_job
                    )
                )
            ).all()
            if any(doc_id_of(c) == doc_id for j in open_jobs for c in j.custom_ids):
                return
            doc = await load_doc(session, doc_id)
            if doc.status is not DocStatus.processing:
                return  # e.g. another chunk of it failed to submit
            jobs = (await session.exec(select(OpenAIBatchJob).where(OpenAIBatchJob.batch_id == doc.batch_id))).all()
            errors = {
                parse_custom_id(cid).page: msg
                for j in jobs
                for cid, msg in j.page_errors.items()
                if doc_id_of(cid) == doc_id
            }
            task = _task(doc)
        result = await asyncio.to_thread(collect_result, task)
        await self.processor._persist(doc_id, result, page_errors=errors)

    # ---------- cancel ----------

    async def cancel_batch(self, batch_id: int) -> None:
        """Cancel the active jobs of a (deleted) batch. Best effort: failures are logged."""
        self._ready.pop(batch_id, None)
        async with SessionLocal() as session:
            jobs = (
                await session.exec(
                    select(OpenAIBatchJob).where(
                        OpenAIBatchJob.batch_id == batch_id, col(OpenAIBatchJob.collected_at).is_(None)
                    )
                )
            ).all()
            active = [j for j in jobs if j.status.active and j.status is not BatchJobStatus.cancelling]
            if not active:
                return
            try:
                api = self.api()
            except BatchApiError as e:
                log.warning("cannot cancel Batch API jobs of batch %d: %s", batch_id, e, extra={"batch_id": batch_id})
                return
            for job in active:
                try:
                    _apply(job, await api.cancel(job.openai_batch_id))
                except BatchApiError as e:
                    log.warning(
                        "could not cancel Batch API job %s: %s",
                        job.openai_batch_id,
                        e,
                        extra={"job": job.openai_batch_id},
                    )
                    continue
                log.info("cancelling Batch API job %s", job.openai_batch_id, extra={"job": job.openai_batch_id})
            await session.commit()

    # ---------- helpers ----------

    async def _broadcast(self, session, batch_id: int) -> None:
        batch = await session.get(Batch, batch_id)
        if batch is None or batch.deleted_at is not None:
            return
        (out,) = await batch_outs(session, [batch])
        await hub.broadcast(BatchEvent(type="batch.updated", batch=out))

    async def open_doc_ids(self) -> set[int]:
        async with SessionLocal() as session:
            return await self._docs_in_open_jobs(session)


def _remote(job: OpenAIBatchJob) -> BatchJob:
    return BatchJob(
        id=job.openai_batch_id,
        status=job.status.value,
        input_file_id=job.input_file_id,
        output_file_id=job.output_file_id,
        error_file_id=job.error_file_id,
        total=job.total_requests,
        completed=job.completed_requests,
        failed=job.failed_requests,
    )


def _task(doc: Doc) -> PipelineTask:
    return PipelineTask(
        input_pdf=store.input_pdf(doc.rel_dir, doc.filename), output_directory=store.doc_dir(doc.rel_dir)
    )


def _status(value: str) -> BatchJobStatus:
    try:
        return BatchJobStatus(value)
    except ValueError:
        log.warning("unknown Batch API status %r, treating it as in_progress", value)
        return BatchJobStatus.in_progress


def _apply(job: OpenAIBatchJob, remote: BatchJob) -> bool:
    """Copy the remote state onto the row. Returns True if anything changed."""
    before = (
        job.status,
        job.completed_requests,
        job.failed_requests,
        job.output_file_id,
        job.error_file_id,
        job.error,
    )
    job.status = _status(remote.status)
    job.total_requests = remote.total or job.total_requests
    job.completed_requests, job.failed_requests = remote.completed, remote.failed
    job.output_file_id = remote.output_file_id or job.output_file_id
    job.error_file_id = remote.error_file_id or job.error_file_id
    if remote.errors:
        job.error = "; ".join(remote.errors)[:2000]
    elif job.status in (BatchJobStatus.expired, BatchJobStatus.failed, BatchJobStatus.cancelled) and not job.error:
        job.error = f"job {job.status.value}"
    after = (
        job.status,
        job.completed_requests,
        job.failed_requests,
        job.output_file_id,
        job.error_file_id,
        job.error,
    )
    if before != after:
        job.updated_at = datetime.now(UTC)
        return True
    return False
