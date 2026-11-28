"""backend/api/processing.py: persistence, failures, bounded concurrency, restart recovery.

The pipeline is replaced by fake steps (``FakeCpuStep`` runs in a thread like raw/cropped, ``FakeLlmStep``
is async like the LLM step), so no PDF is rendered and no LLM is ever called.
"""

import asyncio
import threading
import time

import pytest

from backend.api.enums import ColumnKey, DocStatus, FlagSource
from backend.api.models import Doc, Flag, Page, Row
from backend.api.processing import Processor, processor
from backend.pipeline.models.llm_responses import ExtractionResult, PageTable, TableRow, Uncertainty
from backend.pipeline.models.pipeline_parts import (
    AsyncPipelineStep,
    Pipeline,
    PipelineStep,
    PipelineTask,
    collect_result,
)
from backend.pipeline.models.results import DocResult, PageGeometry, PageResult
from tests.api.helpers import COL_BOUNDS

GEOM = PageGeometry(
    width=1100,
    height=800,
    header=(0, 50),
    row_bounds=[(50, 100), (100, 150)],
    col_bounds=COL_BOUNDS,
)


def _row(n: int, **values: str) -> TableRow:
    return TableRow(row_number=n, **({c.value: "" for c in ColumnKey} | values))


def _page(num: int, rows=(), uncertainties=(), cost: float | None = None) -> PageResult:
    table = PageTable(rows=list(rows), uncertainties=list(uncertainties), page_confidence=0.8)
    return PageResult(num=num, geometry=GEOM, table=table, estimated_cost=cost)


# ---------- _persist ----------


def test_persist_stores_pages_rows_flags_and_cost(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    result = DocResult(
        pages=[
            _page(1, [_row(1, ring_no=" A1 ", weight_g="5"), _row(2, weight_g="abc")], cost=0.001),
            _page(
                2,
                [_row(1, time="8h"), _row(9, species="Pica")],  # row 9 has no geometry
                [Uncertainty(row_number=1, column="Espèce", value_read="?", reason="smudge", confidence=0.3)],
                cost=0.002,
            ),
        ]
    )

    api.run(processor._persist, doc.id, result)

    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.review
    assert stored.num_pages == 2
    assert stored.open_flags == 3
    assert stored.total_cost == pytest.approx(0.003)
    pages = sorted(factory.all(Page, doc_id=doc.id), key=lambda p: p.num)
    assert [(p.num, p.estimated_cost, p.page_confidence) for p in pages] == [(1, 0.001, 0.8), (2, 0.002, 0.8)]
    assert pages[0].col_bounds == GEOM.col_bounds
    rows = sorted(factory.all(Row, page_id=pages[0].id), key=lambda r: r.idx)
    assert [(r.idx, r.y0, r.y1) for r in rows] == [(1, 50, 100), (2, 100, 150)]
    assert rows[0].values["ring_no"] == "A1"
    assert rows[0].corrections == {}
    (orphan,) = [r for r in factory.all(Row, page_id=pages[1].id) if r.idx == 9]
    assert (orphan.y0, orphan.y1) == (0, 0)
    flags = factory.all(Flag, doc_id=doc.id)
    assert sorted((f.page_num, f.row_idx, f.code or f.source.value) for f in flags) == [
        (1, 2, "not_a_number"),
        (2, 1, "llm"),
        (2, 1, "time_format"),
    ]
    assert api.event_types() == ["doc.status", "batch.updated", "review.pending"]


def test_persist_stores_the_raw_frame(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    geom = GEOM.model_copy(update={"raw_transform": (1.0, 0.0, 0.0, 1.0, 40.0, 60.0), "raw_size": (1500, 2000)})
    page = _page(1, [_row(1)], cost=0.0).model_copy(update={"geometry": geom})
    api.run(processor._persist, doc.id, DocResult(pages=[page]))
    (stored,) = factory.all(Page, doc_id=doc.id)
    assert (stored.raw_transform, stored.raw_width, stored.raw_height) == ([1.0, 0.0, 0.0, 1.0, 40.0, 60.0], 1500, 2000)


def test_persist_without_flags_marks_doc_done(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing, num_pages=1)
    api.run(processor._persist, doc.id, DocResult(pages=[_page(1, [_row(1, weight_g="12")], cost=0.0)]))
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.done
    assert stored.open_flags == 0
    assert stored.total_cost == 0.0


def test_persist_without_pages_marks_doc_error(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    api.run(processor._persist, doc.id, DocResult(pages=[]))
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.error
    assert stored.error == "no page produced a result"


@pytest.mark.parametrize(
    ("costs", "total"),
    [
        ([0.002, None, 0.004, None], 0.006),  # pages without a cost are skipped
        ([0.001, 0.002, 0.001], 0.004),
        ([1 / 3, 1 / 3], 0.666667),  # rounded to 6 decimals
        ([None, None], None),  # no cost known -> stays unknown
    ],
)
def test_total_cost_is_sum_of_page_costs(api, factory, costs, total):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    api.run(processor._persist, doc.id, DocResult(pages=[_page(i + 1, cost=c) for i, c in enumerate(costs)]))
    out = api.client.get(f"/api/docs/{doc.slug}").json()
    assert out["total_cost"] == total


def test_reprocessing_replaces_pages_rows_and_all_flags(api, factory):
    p = factory.processed_doc()
    note = factory.flag(p.doc, 1, 3, source=FlagSource.user, message="mine")

    api.run(processor._persist, p.doc.id, DocResult(pages=[_page(1, [_row(1, species="Pica")])]))

    assert factory.get(Flag, note.id) is None
    assert factory.all(Flag, doc_id=p.doc.id) == []
    assert factory.get(Row, p.rows[2].id) is None
    (page,) = factory.all(Page, doc_id=p.doc.id)
    assert [r.idx for r in factory.all(Row, page_id=page.id)] == [1]
    assert factory.get(Doc, p.doc.id).status is DocStatus.done


# ---------- _fail / _process ----------


def test_fail_marks_doc_error_with_message(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    api.run(processor._fail, doc.id, RuntimeError("pdf is broken"))
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.error
    assert stored.error == "RuntimeError: pdf is broken"
    assert api.event_types() == ["doc.status", "batch.updated", "review.pending"]


def test_fail_truncates_long_errors(api, factory):
    doc = factory.doc(factory.batch())
    api.run(processor._fail, doc.id, ValueError("x" * 5000))
    assert len(factory.get(Doc, doc.id).error) == 2000


class FakeCpuStep(PipelineStep):
    """Sync step: records the thread it ran on, reports progress, optionally writes the doc's artifacts."""

    def __init__(self, name: str, log: list, write: bool = False, error: Exception | None = None, delay=0.0):
        setattr(self, "name", name)  # noqa: B010  (`name` is a ClassVar on PipelineStep; fakes need several)
        self.log, self.write, self.error, self.delay = log, write, error, delay
        self.closed = False

    def execute(self, task: PipelineTask) -> None:
        self.log.append((self.name, threading.get_ident(), task.output_directory.name))
        if self.delay:
            time.sleep(self.delay)
        if self.error:
            raise self.error
        task.report(self.name, 1, 1)
        if self.write:
            _write_page(task, 1, cost=0.01)

    def close(self) -> None:
        self.closed = True


class FakeLlmStep(AsyncPipelineStep):
    name = "processed"

    def __init__(self, log: list, delay: float = 0.0):
        self.log, self.delay = log, delay
        self.state = {"now": 0, "max": 0}
        self.limiters: list = []
        self.closed = False

    async def aexecute(self, task: PipelineTask, limiter=None) -> None:
        self.limiters.append(limiter)
        self.log.append(("processed", threading.get_ident(), task.output_directory.name))
        async with limiter or asyncio.Semaphore(1):
            self.state["now"] += 1
            self.state["max"] = max(self.state["max"], self.state["now"])
            await asyncio.sleep(self.delay)
            self.state["now"] -= 1
        task.report(self.name, 1, 1)
        _write_page(task, 1, cost=0.01)

    def execute(self, task: PipelineTask) -> None:
        raise AssertionError("the API must use aexecute")

    async def aclose(self) -> None:
        self.closed = True


def _write_page(task: PipelineTask, num: int, cost: float) -> None:
    (task.step_dir("cropped")).mkdir(parents=True, exist_ok=True)
    (task.step_dir("processed")).mkdir(parents=True, exist_ok=True)
    (task.step_dir("cropped") / f"p{num:03d}.geom.json").write_text(GEOM.model_dump_json())
    extraction = ExtractionResult(
        source="fake",
        table=PageTable(rows=[_row(1, weight_g="12")], page_confidence=0.9),
        input_tokens=1,
        output_tokens=1,
        estimated_cost=cost,
    )
    (task.step_dir("processed") / f"p{num:03d}.json").write_text(extraction.model_dump_json())


def _fake_processor(*steps: PipelineStep, cpu: int = 2, llm: int = 4) -> Processor:
    pipeline = Pipeline()
    for step in steps:
        pipeline.add_step(step)
    return Processor(cpu_concurrency=cpu, llm_concurrency=llm, pipeline_factory=lambda: pipeline)


def _run(api, proc: Processor, *doc_ids: int) -> None:
    async def go():
        proc._pipeline = proc._pipeline_factory()
        await asyncio.gather(*(proc._process(i) for i in doc_ids))

    api.run(go)


def test_process_runs_cpu_steps_in_a_thread_and_llm_on_the_loop(api, factory):
    doc = factory.doc(factory.batch(slug="b"))
    calls: list = []
    llm = FakeLlmStep(calls)
    proc = _fake_processor(FakeCpuStep("raw", calls), FakeCpuStep("cropped", calls), llm)
    loop_thread = api.run(_thread_id)

    _run(api, proc, doc.id)

    assert [c[0] for c in calls] == ["raw", "cropped", "processed"]
    assert calls[0][1] != loop_thread and calls[1][1] != loop_thread  # to_thread
    assert calls[2][1] == loop_thread  # native async
    assert llm.limiters == [proc._llm]  # the shared LLM semaphore
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.done
    assert stored.total_cost == 0.01
    statuses = [(e.doc.status, e.progress and e.progress.step.value) for e in api.events if e.type == "doc.status"]
    assert statuses == [
        (DocStatus.processing, None),
        (DocStatus.processing, "raw"),
        (DocStatus.processing, "cropped"),
        (DocStatus.processing, "processed"),
        (DocStatus.done, None),
    ]


async def _thread_id() -> int:
    return threading.get_ident()


def test_cpu_semaphore_bounds_cpu_steps_across_docs(api, factory):
    batch = factory.batch()
    docs = [factory.doc(batch, f"{i}.pdf") for i in range(4)]
    state = {"now": 0, "max": 0}
    lock = threading.Lock()

    class Counting(FakeCpuStep):
        def execute(self, task):
            with lock:
                state["now"] += 1
                state["max"] = max(state["max"], state["now"])
            time.sleep(0.05)
            with lock:
                state["now"] -= 1

    calls: list = []
    proc = _fake_processor(Counting("raw", calls), FakeLlmStep(calls), cpu=2)

    _run(api, proc, *(d.id for d in docs))

    assert state["max"] == 2
    assert all(factory.get(Doc, d.id).status is DocStatus.done for d in docs)


def test_llm_semaphore_is_shared_across_docs(api, factory):
    batch = factory.batch()
    docs = [factory.doc(batch, f"{i}.pdf") for i in range(5)]
    calls: list = []
    llm = FakeLlmStep(calls, delay=0.05)
    proc = _fake_processor(FakeCpuStep("raw", calls), llm, cpu=5, llm=2)

    _run(api, proc, *(d.id for d in docs))

    assert llm.state["max"] == 2


def test_docs_waiting_for_a_cpu_slot_stay_queued(api, factory):
    batch = factory.batch()
    first, second = factory.doc(batch, "a.pdf"), factory.doc(batch, "b.pdf")
    calls: list = []
    proc = _fake_processor(FakeCpuStep("raw", calls, delay=0.1), FakeLlmStep(calls), cpu=1)
    seen: dict[int, DocStatus] = {}

    async def go():
        proc._pipeline = proc._pipeline_factory()
        t = asyncio.gather(proc._process(first.id), proc._process(second.id))
        await asyncio.sleep(0.05)
        async with api.session_maker() as s:
            for d in (first, second):
                seen[d.id] = (await s.get(Doc, d.id)).status
        await t

    api.run(go)

    assert sorted(seen.values()) == [DocStatus.processing, DocStatus.queued]


def test_process_failure_marks_doc_error(api, factory):
    doc = factory.doc(factory.batch())
    calls: list = []
    proc = _fake_processor(FakeCpuStep("raw", calls, error=OSError("disk full")), FakeLlmStep(calls))

    _run(api, proc, doc.id)

    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.error
    assert stored.error == "OSError: disk full"  # the real exception, no WorkerError wrapper
    assert [c[0] for c in calls] == ["raw"]  # later steps don't run


def test_process_before_start_fails_cleanly(api, factory):
    doc = factory.doc(factory.batch())
    proc = _fake_processor()
    api.run(proc._process, doc.id)
    assert factory.get(Doc, doc.id).error == "RuntimeError: processor not started"


def test_stop_cancels_running_jobs_and_closes_the_pipeline(api, factory):
    doc = factory.doc(factory.batch())
    calls: list = []
    cpu = FakeCpuStep("raw", calls)
    llm = FakeLlmStep(calls, delay=30)
    proc = _fake_processor(cpu, llm)

    async def go():
        await proc.start()
        for _ in range(200):
            if any(c[0] == "processed" for c in calls):
                break
            await asyncio.sleep(0.01)
        await proc.stop()

    api.run(go)

    assert proc._tasks == set()
    assert cpu.closed and llm.closed
    assert factory.get(Doc, doc.id).status is DocStatus.processing  # re-queued on the next start


# ---------- progress ----------


def test_progress_updates_page_count_and_broadcasts_doc_event(api, factory):
    doc = factory.doc(factory.batch(), status=DocStatus.processing)
    api.run(processor._on_progress, doc.id, "raw", 1, 4)

    assert factory.get(Doc, doc.id).num_pages == 4
    (ev,) = api.events
    assert ev.type == "doc.status"
    assert (ev.progress.step.value, ev.progress.page, ev.progress.pages) == ("raw", 1, 4)


# ---------- restart recovery ----------


def test_start_requeues_processing_and_queued_docs(api, factory, monkeypatch):
    batch = factory.batch()
    queued = factory.doc(batch, "a.pdf", status=DocStatus.queued)
    running = factory.doc(batch, "b.pdf", status=DocStatus.processing)
    factory.doc(batch, "c.pdf", status=DocStatus.done)
    factory.doc(batch, "d.pdf", status=DocStatus.error)

    fresh = _fake_processor()
    enqueued: list[list[int]] = []
    monkeypatch.setattr(fresh, "enqueue", enqueued.append)
    api.run(fresh.start)
    api.run(fresh.stop)

    assert enqueued == [[queued.id, running.id]]
    assert factory.get(Doc, running.id).status is DocStatus.queued


def test_concurrency_settings_are_validated(monkeypatch):
    from pydantic import ValidationError

    from backend.api.config import Settings

    assert Settings().llm_concurrency == 16
    assert Settings().cpu_concurrency >= 1
    for env, bad in (("WEB_CPU_CONCURRENCY", "0"), ("WEB_LLM_CONCURRENCY", "-1"), ("WEB_LLM_CONCURRENCY", "many")):
        monkeypatch.setenv(env, bad)
        with pytest.raises(ValidationError):
            Settings()
        monkeypatch.delenv(env)


# ---------- pipeline result -> DocResult ----------


def test_collect_result_forwards_page_cost(tmp_path):
    out = tmp_path / "doc"
    (out / "cropped").mkdir(parents=True)
    (out / "processed").mkdir()
    (out / "cropped" / "p001.geom.json").write_text(GEOM.model_dump_json())
    extraction = ExtractionResult(
        source="test-model",
        table=PageTable(rows=[_row(1)], page_confidence=0.9),
        input_tokens=100,
        output_tokens=50,
        estimated_cost=0.0025,
    )
    (out / "processed" / "p001.json").write_text(extraction.model_dump_json())
    pdf = tmp_path / "in.pdf"
    pdf.write_bytes(b"%PDF-1.4\n")

    result = collect_result(PipelineTask(input_pdf=pdf, output_directory=out))

    (page,) = result.pages
    assert page.num == 1
    assert page.estimated_cost == 0.0025
    assert page.geometry == GEOM
