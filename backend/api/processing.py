"""Document processing inside the API process, with bounded asyncio concurrency.

- Unit of work = one Doc (file). Every enqueued doc gets an asyncio task.
- CPU-bound steps (``raw``: pdftoppm, ``cropped``: OpenCV) run in threads via ``asyncio.to_thread``, guarded by
  the CPU semaphore (``WEB_CPU_CONCURRENCY``). Both release the GIL for their heavy parts.
- Async steps (the LLM call) run on the event loop; one LLM semaphore (``WEB_LLM_CONCURRENCY``) bounds the
  requests in flight across all documents, so every page of a doc can fan out at once.
- This module persists results and broadcasts WS events directly; there is no IPC.
- Batches in ``batch`` mode run only the local steps here; the LLM step goes through the OpenAI Batch API
  (``backend/api/batch_jobs.py``).
"""

import asyncio
import logging
import time
import traceback
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import groupby

from sqlmodel import col, delete, select, update

from backend.api.batch_jobs import BatchJobManager
from backend.api.config import settings
from backend.api.db import SessionLocal
from backend.api.enums import ArtifactState, DocStatus, ProcessingMode
from backend.api.flags import make_flags, meta_flag, row_values
from backend.api.hub import hub
from backend.api.models import Doc, Flag, Page, Row, pk
from backend.api.queries import doc_events, load_doc
from backend.api.schemas import Progress
from backend.api.storage import store
from backend.pipeline import AsyncPipelineStep, Pipeline, PipelineStep, PipelineTask, build_pipeline
from backend.pipeline.models.pipeline_parts import collect_result, page_stem
from backend.pipeline.models.results import DocResult

log = logging.getLogger(__name__)


class Processor:
    def __init__(
        self,
        cpu_concurrency: int,
        llm_concurrency: int,
        pipeline_factory: Callable[[], Pipeline] = build_pipeline,
    ):
        self.cpu_concurrency = cpu_concurrency
        self.llm_concurrency = llm_concurrency
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cpu: asyncio.Semaphore | None = None
        self._llm: asyncio.Semaphore | None = None
        self._submit_lock: asyncio.Lock | None = None
        self.batch_jobs = BatchJobManager(self)
        self._pipeline_factory = pipeline_factory
        self._pipeline: Pipeline | None = None
        self._tasks: set[asyncio.Task] = set()

    # ---------- semaphores (one pair per event loop: the app has one, tests start several) ----------

    def _bind(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._cpu = asyncio.Semaphore(self.cpu_concurrency)
            self._llm = asyncio.Semaphore(self.llm_concurrency)
            self._submit_lock = asyncio.Lock()

    @property
    def cpu_semaphore(self) -> asyncio.Semaphore:
        """Guards ``raw`` + ``cropped`` (threads)."""
        self._bind()
        assert self._cpu is not None
        return self._cpu

    @property
    def llm_semaphore(self) -> asyncio.Semaphore:
        """Guards LLM requests in flight, shared by all documents."""
        self._bind()
        assert self._llm is not None
        return self._llm

    @property
    def submit_lock(self) -> asyncio.Lock:
        """Serialises Batch API submissions (one batch is never submitted twice)."""
        self._bind()
        assert self._submit_lock is not None
        return self._submit_lock

    # ---------- lifecycle ----------

    async def start(self) -> None:
        if self._pipeline is None:
            self._pipeline = self._pipeline_factory().setup()

        in_jobs = await self.batch_jobs.open_doc_ids()  # waiting for OpenAI: the poller picks them up again
        async with SessionLocal() as session:  # recover after a crash/restart
            await session.exec(
                update(Doc)
                .where(col(Doc.status) == DocStatus.processing, col(Doc.id).not_in(in_jobs))
                .values(status=DocStatus.queued)
            )
            await session.commit()
            queued = (
                await session.exec(select(Doc.id).where(Doc.status == DocStatus.queued).order_by(col(Doc.id)))
            ).all()
        self.enqueue([i for i in queued if i is not None])
        if in_jobs:
            log.info("resuming %d doc(s) on the OpenAI Batch API", len(in_jobs), extra={"count": len(in_jobs)})
        self._spawn(self.batch_jobs.run_poller())

    async def cancel_batch(self, batch_id: int) -> None:
        """Called when a batch is deleted: cancel its in-flight OpenAI batch jobs (best effort)."""
        await self.batch_jobs.cancel_batch(batch_id)

    async def stop(self) -> None:
        """Cancel running jobs (their docs are re-queued on the next start) and release the pipeline."""
        tasks = list(self._tasks)
        for t in tasks:
            t.cancel()
        if tasks:
            # A cancelled to_thread() call returns at once; the thread itself finishes its current step.
            await asyncio.gather(*tasks, return_exceptions=True)
            log.info("cancelled %d running job(s)", len(tasks), extra={"count": len(tasks)})
        await self.batch_jobs.aclose()
        if self._pipeline is not None:
            pipeline, self._pipeline = self._pipeline, None
            await pipeline.aclose()

    # ---------- jobs ----------

    def enqueue(self, doc_ids: list[int]) -> None:
        if doc_ids:
            log.info("enqueued %d doc(s)", len(doc_ids), extra={"count": len(doc_ids)})
        for doc_id in doc_ids:
            self._spawn(self._process(doc_id))

    def _spawn(self, coro) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)
        return t

    async def _process(self, doc_id: int) -> None:
        async with SessionLocal() as session:
            doc = await load_doc(session, doc_id)
            input_pdf = store.input_pdf(doc.rel_dir, doc.filename)
            out_dir = store.doc_dir(doc.rel_dir)
            ctx = {"batch": doc.batch.slug, "doc": doc.slug, "doc_id": doc_id}
            batch_id, mode = doc.batch_id, doc.batch.processing_mode
        progress = _ProgressRelay(self, doc_id)
        task = PipelineTask(input_pdf=input_pdf, output_directory=out_dir, on_progress=progress.report)
        t0 = time.perf_counter()
        try:
            await self._run_pipeline(doc_id, task, ctx, local_only=mode is ProcessingMode.batch)
            await progress.drain()
            if mode is ProcessingMode.batch:
                log.info("doc %s cropped, waiting for the Batch API submission", ctx["doc"], extra=ctx)
                await self.batch_jobs.doc_ready(batch_id, doc_id)
                return
            result = await asyncio.to_thread(collect_result, task)
            doc = await self._persist(doc_id, result)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await progress.drain()
            ms = round((time.perf_counter() - t0) * 1000)
            log.exception("doc %s failed after %d ms", ctx["doc"], ms, extra={**ctx, "duration_ms": ms})
            await self._fail(doc_id, exc)
            if mode is ProcessingMode.batch:
                await self.batch_jobs.maybe_submit(batch_id)  # the other docs of the batch may be waiting for this one
        else:
            ms = round((time.perf_counter() - t0) * 1000)
            log.info(
                "doc %s finished: %s, %s page(s), %d open flag(s), %d ms, cost %s",
                doc.slug,
                doc.status.value,
                doc.num_pages,
                doc.open_flags,
                ms,
                doc.total_cost,
                extra={
                    **ctx,
                    "status": doc.status.value,
                    "pages": doc.num_pages,
                    "open_flags": doc.open_flags,
                    "duration_ms": ms,
                    "total_cost": doc.total_cost,
                },
            )

    async def _run_pipeline(self, doc_id: int, task: PipelineTask, ctx: dict, local_only: bool = False) -> None:
        """Run the steps in order: sync groups in a thread under the CPU semaphore, async steps on the loop.

        ``local_only`` (Batch API mode): stop before the first async step (the LLM). Its post-processing runs when
        the batch results are unpacked. The doc becomes ``processing`` once it gets its first slot, so waiting
        docs stay ``queued``.
        """
        if self._pipeline is None:
            raise RuntimeError("processor not started")
        steps = self._pipeline.steps
        if local_only:
            first_async = next((i for i, s in enumerate(steps) if isinstance(s, AsyncPipelineStep)), len(steps))
            steps = steps[:first_async]
        started = False
        for is_async, group in groupby(steps, key=lambda s: isinstance(s, AsyncPipelineStep)):
            steps: list[PipelineStep] = list(group)
            if is_async:
                if not started:
                    started = await self._mark_processing(doc_id, ctx)
                for step in steps:
                    assert isinstance(step, AsyncPipelineStep)
                    await step.aexecute(task, self.llm_semaphore)
            else:
                async with self.cpu_semaphore:
                    if not started:
                        started = await self._mark_processing(doc_id, ctx)
                    await asyncio.to_thread(Pipeline.run_steps, task, steps)

    async def _mark_processing(self, doc_id: int, ctx: dict) -> bool:
        async with SessionLocal() as session:
            doc = await load_doc(session, doc_id)
            doc.status, doc.error, doc.updated_at = DocStatus.processing, None, datetime.now(UTC)
            await session.commit()
            await hub.broadcast(*await doc_events(session, doc))
        log.info("doc %s started (%s)", doc.slug, doc.filename, extra=ctx)
        return True

    async def _persist(self, doc_id: int, result: DocResult, page_errors: dict[int, str] | None = None) -> Doc:
        """Replace the doc's pages, rows and flags with ``result``.

        ``page_errors`` (Batch API mode): pages without a result, recorded in ``Doc.error``; the doc only becomes
        ``error`` if no page has a result at all.
        """
        async with SessionLocal() as session:
            doc = await load_doc(session, doc_id)
            page_ids = select(Page.id).where(Page.doc_id == doc_id)
            await session.exec(delete(Row).where(col(Row.page_id).in_(page_ids)))
            await session.exec(delete(Page).where(col(Page.doc_id) == doc_id))
            await session.exec(delete(Flag).where(col(Flag.doc_id) == doc_id))

            n_flags = 0
            page_costs: list[float] = []
            for pr in result.pages:
                g = pr.geometry
                page = Page(
                    doc_id=doc_id,
                    num=pr.num,
                    width=g.width,
                    height=g.height,
                    col_bounds=g.col_bounds,
                    page_confidence=pr.table.page_confidence,
                    estimated_cost=pr.estimated_cost,
                    raw_transform=list(g.raw_transform) if g.raw_transform else None,
                    raw_width=g.raw_size[0] if g.raw_size else None,
                    raw_height=g.raw_size[1] if g.raw_size else None,
                    ringer=doc.batch.ringer,
                    year=doc.batch.year,
                    first_ring_no=doc.batch.first_ring_no,
                )
                if pr.estimated_cost is not None:
                    page_costs.append(pr.estimated_cost)
                session.add(page)
                await session.flush()
                for r in pr.table.rows:
                    y0, y1 = g.row_bounds[r.row_number - 1] if 0 < r.row_number <= len(g.row_bounds) else (0, 0)
                    session.add(Row(page_id=pk(page), idx=r.row_number, y0=y0, y1=y1, values=row_values(r)))
                for f in make_flags(pr) + ([] if page.meta_complete else [meta_flag()]):
                    session.add(Flag(doc_id=doc_id, page_num=pr.num, **f))
                    n_flags += 1

            if not result.pages:
                doc.status, doc.error = DocStatus.error, "no page produced a result"
            else:
                doc.status = DocStatus.review if n_flags else DocStatus.done
                doc.error = None
            if page_errors:
                listed = "; ".join(f"{page_stem(n)}: {msg}" for n, msg in sorted(page_errors.items()))
                doc.error = f"{len(page_errors)} page(s) without a result: {listed}"[:2000]
            doc.num_pages = doc.num_pages or len(result.pages)
            doc.open_flags = n_flags
            if page_costs:
                doc.total_cost = round(sum(page_costs), 6)
            doc.updated_at = datetime.now(UTC)
            await session.commit()
            await hub.broadcast(*await doc_events(session, doc))
        await store.after_processing(doc.rel_dir)
        return doc

    async def _fail(self, doc_id: int, exc: BaseException) -> None:
        async with SessionLocal() as session:
            doc = await load_doc(session, doc_id)
            doc.status = DocStatus.error
            doc.error = "".join(traceback.format_exception_only(exc)).strip()[-2000:]
            doc.updated_at = datetime.now(UTC)
            await session.commit()
            await hub.broadcast(*await doc_events(session, doc))

    # ---------- progress ----------

    async def _on_progress(self, doc_id: int, step: str, page: int, pages: int) -> None:
        async with SessionLocal() as session:
            doc = await load_doc(session, doc_id)
            if step == ArtifactState.raw and doc.num_pages != pages:
                doc.num_pages = pages
                await session.commit()
            events = await doc_events(session, doc, Progress(step=ArtifactState(step), page=page, pages=pages))
        await hub.broadcast(events[0])  # only the DocEvent; counts don't change mid-run


class _ProgressRelay:
    """Hands ``on_progress`` calls (from a step thread or the loop) to the loop, in order, for one doc.

    ``drain`` waits for every pending event, so the final status is never overtaken by a progress event.
    """

    def __init__(self, processor: Processor, doc_id: int):
        self._processor = processor
        self._doc_id = doc_id
        self._loop = asyncio.get_running_loop()
        self._lock = asyncio.Lock()  # FIFO: events are handled in the order they were reported
        self._pending: list[asyncio.Task] = []

    def report(self, step: str, page: int, pages: int) -> None:
        self._loop.call_soon_threadsafe(self._schedule, step, page, pages)

    def _schedule(self, step: str, page: int, pages: int) -> None:
        self._pending.append(self._processor._spawn(self._send(step, page, pages)))

    async def _send(self, step: str, page: int, pages: int) -> None:
        async with self._lock:
            try:
                await self._processor._on_progress(self._doc_id, step, page, pages)
            except Exception:
                log.warning(
                    "progress event for doc %d failed", self._doc_id, exc_info=True, extra={"doc_id": self._doc_id}
                )

    async def drain(self) -> None:
        await asyncio.sleep(0)  # let callbacks queued by call_soon_threadsafe run first
        while self._pending:
            pending, self._pending = self._pending, []
            await asyncio.gather(*pending, return_exceptions=True)


processor = Processor(settings.cpu_concurrency, settings.llm_concurrency)
