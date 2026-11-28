"""Batch API mode of the web app (backend/api/batch_jobs.py) against the fake OpenAI server: no network.

Local steps are a fake that writes cropped pages; the LLM step is the real ``LlmExtractor`` (so the request body
is the real one) whose client talks to ``tests/fake_openai.FakeOpenAI``.
"""

import asyncio
import json

import pytest

from backend.api.batch_jobs import BatchModeUnavailable
from backend.api.enums import BatchJobStatus, DocStatus, ProcessingMode
from backend.api.models import Batch, Doc, OpenAIBatchJob, Page, Row
from backend.api.processing import Processor, processor
from backend.pipeline import Pipeline, PipelineStep, PipelineTask
from backend.pipeline.batch_api import BatchApi
from backend.pipeline.llm_request import BATCH_DISCOUNT, estimate_cost
from backend.pipeline.models.llm_responses import ExtractionResult
from backend.pipeline.settings import settings as pipeline_settings
from backend.pipeline.steps import LlmExtractor, LlmPostprocessor
from tests.api.helpers import COL_BOUNDS
from tests.api.test_processing import GEOM
from tests.fake_openai import FakeOpenAI, table_body

PAGE_COST = round(estimate_cost("openai", "gpt-4o", 1000, 400) * BATCH_DISCOUNT, 6)


class FakeCrop(PipelineStep):
    """Writes ``pages[doc dir name]`` (default 2) cropped pages + geometry, like raw + cropped would."""

    name = "cropped"

    def __init__(self):
        self.pages: dict[str, int] = {}
        self.fail: set[str] = set()

    def execute(self, task: PipelineTask) -> None:
        if task.output_directory.name in self.fail:
            raise OSError("broken pdf")
        d = task.step_dir("cropped")
        d.mkdir(parents=True, exist_ok=True)
        n = self.pages.get(task.output_directory.name, 2)
        for i in range(1, n + 1):
            (d / f"p{i:03d}.jpg").write_bytes(b"\xff\xd8" + bytes([i]))
            (d / f"p{i:03d}.geom.json").write_text(GEOM.model_dump_json())
            task.report("cropped", i, n)


@pytest.fixture
def bp(api, monkeypatch):
    """The global processor wired to a fake crop step, the real LlmExtractor and the fake OpenAI server."""
    server = FakeOpenAI()
    llm = LlmExtractor(pipeline_settings.llm.model_copy(update={"model_name": "openai/gpt-4o"}))
    llm.setup()
    llm.client = server.client()
    crop = FakeCrop()
    pipeline = Pipeline().add_step(crop).add_step(llm).add_step(LlmPostprocessor())
    monkeypatch.setattr(processor, "_pipeline", pipeline)
    monkeypatch.setattr(processor.batch_jobs, "_ready", {})
    monkeypatch.setattr(processor.batch_jobs, "api_override", None)
    monkeypatch.setattr(pipeline_settings.batch, "poll_interval_seconds", 0.01)
    env = type("BP", (), {"server": server, "crop": crop, "llm": llm, "api": api})()
    yield env
    api.run(llm.aclose)


def _batch_with_docs(factory, n_docs=2, slug="b"):
    batch = factory.batch(slug=slug, processing_mode=ProcessingMode.batch)
    return batch, [factory.doc(batch, f"{i}.pdf", slug=f"d{i}") for i in range(1, n_docs + 1)]


def _process(api, *doc_ids):
    async def go():
        await asyncio.gather(*(processor._process(i) for i in doc_ids))

    api.run(go)


def _poll(api, times=1):
    for _ in range(times):
        api.run(processor.batch_jobs.poll_once)


def _jobs(factory, batch_id):
    return sorted(factory.all(OpenAIBatchJob, batch_id=batch_id), key=lambda j: j.created_at)


# ---------- API surface ----------


def test_upload_defaults_to_realtime_and_accepts_batch(api):
    assert api.upload("A", ["a.pdf"]).json()["processing_mode"] == "realtime"
    res = api.upload("B", ["b.pdf"], mode="batch")
    assert res.status_code == 201
    assert res.json()["processing_mode"] == "batch"
    assert res.json()["batch_jobs"] == []
    docs = api.client.get(f"/api/batches/{res.json()['slug']}/docs").json()["items"]
    assert docs[0]["processing_mode"] == "batch"


@pytest.mark.parametrize("bad", ["fast", "BATCH", " batch", "batch; DROP TABLE batch"])  # "" = not sent = default
def test_upload_rejects_unknown_modes(api, bad):
    assert api.upload("A", ["a.pdf"], mode=bad).status_code == 422
    assert api.client.get("/api/batches").json()["total"] == 0


# ---------- happy path ----------


def test_batch_mode_happy_path(bp, api, factory):
    batch, docs = _batch_with_docs(factory)

    _process(api, docs[0].id)
    assert _jobs(factory, batch.id) == []  # waits for the other doc's local steps
    assert factory.get(Doc, docs[0].id).status is DocStatus.processing
    _process(api, docs[1].id)

    (job,) = _jobs(factory, batch.id)
    expected = [f"{batch.id}:{d.id}:p{n:03d}" for d in docs for n in (1, 2)]
    assert job.custom_ids == expected
    assert job.status is BatchJobStatus.validating and job.total_requests == 4
    lines = bp.server.input_lines(job.openai_batch_id)
    assert [line["custom_id"] for line in lines] == expected
    image = api.batches_dir / "b" / "d1" / "cropped" / "p001.jpg"
    assert lines[0]["body"] == bp.llm.request_body(image)  # the exact realtime request body
    assert lines[0]["url"] == "/v1/chat/completions"

    out = api.client.get("/api/batches/b").json()
    assert out["batch_jobs"][0]["status"] == "validating"

    api.events.clear()
    _poll(api)  # -> in_progress, 2/4
    job = factory.get(OpenAIBatchJob, job.openai_batch_id)
    assert (job.status, job.completed_requests) == (BatchJobStatus.in_progress, 2)
    assert api.event_types() == ["batch.updated"]
    assert api.events[0].batch.batch_jobs[0].completed_requests == 2

    _poll(api)  # -> completed, collected
    job = factory.get(OpenAIBatchJob, job.openai_batch_id)
    assert job.status is BatchJobStatus.completed and job.collected_at is not None
    assert job.page_errors == {}
    for d in docs:
        stored = factory.get(Doc, d.id)
        assert stored.status is DocStatus.done, stored.error
        assert stored.error is None
        assert stored.total_cost == pytest.approx(2 * PAGE_COST)
        pages = sorted(factory.all(Page, doc_id=d.id), key=lambda p: p.num)
        assert [(p.num, p.estimated_cost) for p in pages] == [(1, PAGE_COST), (2, PAGE_COST)]
        assert pages[0].col_bounds == COL_BOUNDS
        rows = sorted(factory.all(Row, page_id=pages[0].id), key=lambda r: r.idx)
        assert [r.values["species"] for r in rows] == ["Tannenmeise", "Tannenmeise"]  # ditto resolved
        assert rows[0].values["age"] == "Fd"  # dj -> Fd
    result = ExtractionResult.model_validate_json(
        (api.batches_dir / "b" / "d2" / "processed" / "p002.json").read_text()
    )
    assert result.batch_api and result.postprocessed
    assert (api.batches_dir / "b" / "d2" / "processed" / "p002.md").exists()
    b = bp.server.batches[job.openai_batch_id]
    assert set(bp.server.deleted) == {b["input_file_id"], b["output_file_id"]}
    assert api.client.get("/api/batches/b").json()["counts"]["done"] == 2

    _poll(api)  # nothing left to do: no further calls
    assert bp.server.calls.count(f"GET /batches/{job.openai_batch_id}") == 2


def test_batch_cost_is_half_the_realtime_cost(bp, api, factory):
    full = estimate_cost("openai", "gpt-4o", 1000, 400)
    _batch, (doc,) = _batch_with_docs(factory, 1)
    bp.crop.pages["d1"] = 1
    _process(api, doc.id)
    _poll(api, 2)
    assert factory.get(Doc, doc.id).total_cost == pytest.approx(full * BATCH_DISCOUNT, abs=1e-6)


# ---------- chunking ----------


def test_large_batches_are_split_into_several_jobs(bp, api, factory, monkeypatch):
    monkeypatch.setattr(pipeline_settings.batch, "max_requests", 3)
    batch, docs = _batch_with_docs(factory)  # 4 pages -> jobs of 3 + 1; d2 spans both
    bp.server.script = ["completed"]
    _process(api, *(d.id for d in docs))

    jobs = _jobs(factory, batch.id)
    assert [len(j.custom_ids) for j in jobs] == [3, 1]

    api.run(processor.batch_jobs._poll_job, jobs[0].openai_batch_id)  # only the first job
    assert factory.get(Doc, docs[0].id).status is DocStatus.done
    assert factory.get(Doc, docs[1].id).status is DocStatus.processing  # p002 is still in the second job

    _poll(api)
    assert factory.get(Doc, docs[1].id).status is DocStatus.done
    assert len(factory.all(Page, doc_id=docs[1].id)) == 2


def test_byte_limit_splits_jobs(bp, api, factory, monkeypatch):
    batch, docs = _batch_with_docs(factory)
    line = len(json.dumps(bp.llm.request_body(_first_image(api, factory, bp))))
    monkeypatch.setattr(pipeline_settings.batch, "max_bytes", line * 2 + 400)
    _process(api, *(d.id for d in docs))
    assert [len(j.custom_ids) for j in _jobs(factory, batch.id)] == [2, 2]


def _first_image(api, factory, bp):
    """Size probe: one cropped page as FakeCrop writes it."""
    path = api.batches_dir / "probe.jpg"
    path.write_bytes(b"\xff\xd8\x01")
    return path


# ---------- failures ----------


def test_per_page_errors_are_recorded_and_the_rest_persisted(bp, api, factory):
    batch, (doc,) = _batch_with_docs(factory, 1)
    bp.crop.pages["d1"] = 3

    def respond(cid, body):
        if cid.endswith("p002"):
            return 500, {"error": {"message": "server overloaded"}}
        if cid.endswith("p003"):
            return {"error": {"code": "invalid_request", "message": "image too large"}}
        return 200, table_body()

    bp.server.respond = respond
    _process(api, doc.id)
    _poll(api, 2)

    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.done
    assert stored.error == (
        "2 page(s) without a result: p002: HTTP 500: server overloaded; p003: invalid_request: image too large"
    )
    assert [p.num for p in factory.all(Page, doc_id=doc.id)] == [1]
    (job,) = _jobs(factory, batch.id)
    assert job.failed_requests == 2
    b = bp.server.batches[job.openai_batch_id]
    assert set(bp.server.deleted) == {b["input_file_id"], b["output_file_id"], b["error_file_id"]}


def test_invalid_llm_output_in_a_line_is_a_page_error(bp, api, factory):
    _batch, (doc,) = _batch_with_docs(factory, 1)
    bad = table_body()
    bad["choices"][0]["finish_reason"] = "length"
    bp.server.respond = lambda cid, body: (200, bad if cid.endswith("p001") else table_body())
    _process(api, doc.id)
    _poll(api, 2)
    stored = factory.get(Doc, doc.id)
    assert "p001: p001.jpg: output ended early (finish_reason=length)" in stored.error
    assert [p.num for p in factory.all(Page, doc_id=doc.id)] == [2]


def test_malformed_and_foreign_custom_ids_are_ignored(bp, api, factory, caplog):
    batch, (doc,) = _batch_with_docs(factory, 1)
    bp.crop.pages["d1"] = 1
    _process(api, doc.id)
    (job,) = _jobs(factory, batch.id)
    _poll(api, 2)  # completed + collected; now replay a tampered output file

    b = bp.server.batches[job.openai_batch_id]
    good = json.loads(bp.server.files[b["output_file_id"]])
    tampered = [
        "not json",
        json.dumps({**good, "custom_id": "../../etc:1:p001"}),
        json.dumps({**good, "custom_id": f"{batch.id}:999:p001"}),  # well-formed, not in this job
        json.dumps(good),
        json.dumps(good),  # duplicate
    ]
    bp.server.files[b["output_file_id"]] = "\n".join(tampered).encode()

    async def reopen():
        async with api.session_maker() as s:
            j = await s.get(OpenAIBatchJob, job.openai_batch_id)
            j.collected_at = None
            await s.commit()

    api.run(reopen)
    _poll(api)

    assert "unreadable output line(s) skipped" in caplog.text
    assert f"ignoring unexpected custom_id {batch.id}:999:p001" in caplog.text
    assert factory.get(Doc, doc.id).status is DocStatus.done
    assert not (api.batches_dir / "b" / "999").exists()


@pytest.mark.parametrize("final", ["expired", "failed"])
def test_expired_or_failed_job_marks_the_docs_error(bp, api, factory, final):
    batch, (doc,) = _batch_with_docs(factory, 1)
    bp.server.script = ["in_progress", final]
    _process(api, doc.id)
    _poll(api, 2)

    reason = "provider rejected the batch" if final == "failed" else f"job {final}"  # OpenAI's errors.data
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.error
    assert stored.error == f"2 page(s) without a result: p001: no result ({reason}); p002: no result ({reason})"
    (job,) = _jobs(factory, batch.id)
    assert job.collected_at is not None and job.error == reason
    assert bp.server.deleted == [bp.server.batches[job.openai_batch_id]["input_file_id"]]


def test_unsupported_endpoint_fails_the_docs_cleanly(bp, api, factory):
    bp.llm.client = FakeOpenAI(unsupported=True).client()
    batch, docs = _batch_with_docs(factory)
    _process(api, *(d.id for d in docs))

    for d in docs:
        stored = factory.get(Doc, d.id)
        assert stored.status is DocStatus.error
        assert "BatchApiUnsupported: upload: the LLM endpoint does not support the Batch API" in stored.error
    assert _jobs(factory, batch.id) == []
    _poll(api)  # nothing to poll, the loop stays healthy


def test_poll_errors_are_retried(bp, api, factory, caplog):
    _batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    good = bp.server.unsupported
    bp.server.unsupported = True  # e.g. a proxy hiccup
    _poll(api)
    assert "retrying next poll" in caplog.text
    bp.server.unsupported = good
    _poll(api, 2)
    assert factory.get(Doc, doc.id).status is DocStatus.done


def test_a_doc_failing_locally_does_not_block_the_batch(bp, api, factory):
    batch, docs = _batch_with_docs(factory)
    bp.crop.fail.add("d1")
    _process(api, *(d.id for d in docs))

    assert factory.get(Doc, docs[0].id).error == "OSError: broken pdf"
    (job,) = _jobs(factory, batch.id)
    assert all(f":{docs[1].id}:" in c for c in job.custom_ids)


def test_doc_without_cropped_pages_is_an_error_and_not_sent(bp, api, factory):
    batch, docs = _batch_with_docs(factory)
    bp.crop.pages["d1"] = 0
    _process(api, *(d.id for d in docs))
    assert factory.get(Doc, docs[0].id).error == "no page produced a result"
    (job,) = _jobs(factory, batch.id)
    assert len(job.custom_ids) == 2


def test_pipeline_without_llm_step_cannot_submit(bp, api, factory, monkeypatch):
    monkeypatch.setattr(processor, "_pipeline", Pipeline().add_step(bp.crop))
    _batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    assert "BatchModeUnavailable: the pipeline has no LLM step" in factory.get(Doc, doc.id).error
    with pytest.raises(BatchModeUnavailable):
        processor.batch_jobs.extractor()


# ---------- restart + cancel ----------


def test_restart_resumes_polling_without_requeueing(bp, api, factory, monkeypatch):
    batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    (job,) = _jobs(factory, batch.id)
    other = factory.doc(factory.batch(slug="rt"), "x.pdf", status=DocStatus.processing)  # realtime, interrupted

    fresh = Processor(cpu_concurrency=1, llm_concurrency=1)
    fresh._pipeline = processor._pipeline  # already set up with the fake client (start() keeps it)
    monkeypatch.setattr(processor, "batch_jobs", fresh.batch_jobs)  # routes + _persist go through `processor`
    fresh.batch_jobs.processor = fresh
    enqueued: list[list[int]] = []
    monkeypatch.setattr(fresh, "enqueue", enqueued.append)

    async def go():
        await fresh.start()  # spawns the poller (interval 0.01 s)
        for _ in range(300):
            async with api.session_maker() as s:
                if (await s.get(OpenAIBatchJob, job.openai_batch_id)).collected_at is not None:
                    break
            await asyncio.sleep(0.01)
        await fresh.stop()

    api.run(go)

    assert enqueued == [[other.id]]  # only the realtime doc is re-run
    assert factory.get(Doc, doc.id).status is DocStatus.done
    assert factory.get(OpenAIBatchJob, job.openai_batch_id).collected_at is not None


def test_recollecting_never_overwrites_a_persisted_doc(bp, api, factory):
    """A crash between persisting the docs and marking the job collected re-collects it on the next start;
    docs that already left ``processing`` (maybe being reviewed) are not persisted again."""
    batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    _poll(api, 2)
    (job,) = _jobs(factory, batch.id)
    (row, *_) = factory.all(Row)

    async def edit_and_reopen():
        async with api.session_maker() as s:
            r = await s.get(Row, row.id)
            r.corrections = {"species": "Kohlmeise"}
            j = await s.get(OpenAIBatchJob, job.openai_batch_id)
            j.collected_at = None
            await s.commit()

    api.run(edit_and_reopen)
    _poll(api)
    assert factory.get(Row, row.id).corrections == {"species": "Kohlmeise"}


def test_deleting_a_batch_cancels_its_jobs(bp, api, factory):
    batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    (job,) = _jobs(factory, batch.id)

    assert api.client.delete("/api/batches/b").status_code == 204

    assert bp.server.batches[job.openai_batch_id]["status"] == "cancelling"
    assert f"POST /batches/{job.openai_batch_id}/cancel" in bp.server.calls
    assert factory.get(OpenAIBatchJob, job.openai_batch_id).status is BatchJobStatus.cancelling
    _poll(api)  # -> cancelled; results of a deleted batch are dropped, remote files removed
    job = factory.get(OpenAIBatchJob, job.openai_batch_id)
    assert job.status is BatchJobStatus.cancelled and job.collected_at is not None
    assert factory.all(Page, doc_id=doc.id) == []
    assert bp.server.batches[job.openai_batch_id]["input_file_id"] in bp.server.deleted


def test_deleting_a_batch_before_submission_submits_nothing(bp, api, factory):
    batch, docs = _batch_with_docs(factory)
    _process(api, docs[0].id)
    assert api.client.delete("/api/batches/b").status_code == 204
    _process(api, docs[1].id)
    assert _jobs(factory, batch.id) == []
    assert bp.server.calls == []


def test_cancel_failure_is_logged_not_raised(bp, api, factory, caplog):
    _batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    bp.server.unsupported = True
    assert api.client.delete("/api/batches/b").status_code == 204
    assert "could not cancel Batch API job" in caplog.text


def test_realtime_batches_never_touch_the_batch_api(bp, api, factory, monkeypatch):
    batch = factory.batch(slug="rt")
    doc = factory.doc(batch, "a.pdf", slug="d1")
    calls = []

    async def fake_aexecute(task, limiter=None):
        calls.append(task.output_directory.name)

    monkeypatch.setattr(bp.llm, "aexecute", fake_aexecute)
    _process(api, doc.id)
    assert calls == ["d1"]
    assert bp.server.calls == []
    assert factory.all(OpenAIBatchJob, batch_id=batch.id) == []
    assert factory.get(Batch, batch.id).processing_mode is ProcessingMode.realtime


def test_batch_api_override_is_used(bp, api, factory):
    other = FakeOpenAI()
    processor.batch_jobs.api_override = BatchApi(other.client())
    _batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    assert len(other.batches) == 1 and bp.server.batches == {}


# ---------- job-level failure reason ----------


def test_failed_job_reason_is_on_the_doc(bp, api, factory):
    bp.server.script = ["failed"]
    _batch, (doc,) = _batch_with_docs(factory, 1)
    _process(api, doc.id)
    _poll(api)
    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.error
    assert "p001: no result (provider rejected the batch)" in stored.error
    assert api.client.get("/api/batches/b").json()["batch_jobs"][0]["error"] == "provider rejected the batch"


# ---------- LLM_BATCH_* settings ----------


def test_batch_settings_give_the_batch_api_its_own_extractor(bp, api, factory, monkeypatch):
    import backend.api.batch_jobs as api_batch_jobs
    from backend.pipeline.settings import Settings

    monkeypatch.setenv("LLM_BATCH_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("LLM_BATCH_API_KEY", "sk-batch")
    monkeypatch.setenv("LLM_BATCH_MODEL_NAME", "openai/gpt-4o-mini")
    monkeypatch.setattr(api_batch_jobs, "pipeline_settings", Settings())
    other = FakeOpenAI()
    processor.batch_jobs.api_override = BatchApi(other.client())  # never the real api.openai.com
    _batch, (doc,) = _batch_with_docs(factory, 1)

    _process(api, doc.id)

    ext = processor.batch_jobs._batch_extractor
    assert ext is not None and ext is not bp.llm
    assert (ext.model, str(ext.client.base_url)) == ("openai/gpt-4o-mini", "https://api.openai.com/v1/")
    (bid,) = other.batches
    assert {line["body"]["model"] for line in other.input_lines(bid)} == {"openai/gpt-4o-mini"}
    assert bp.llm.model == "openai/gpt-4o"  # realtime untouched
    api.run(processor.batch_jobs.aclose)
    assert processor.batch_jobs._batch_extractor is None


def test_without_batch_settings_the_pipeline_step_is_reused(bp, api, factory):
    assert processor.batch_jobs.extractor() is bp.llm
