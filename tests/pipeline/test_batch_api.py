"""backend/pipeline/batch_api.py against the fake OpenAI server (no network)."""

import asyncio
import json

import pytest

from backend.pipeline.batch_api import (
    BatchApi,
    BatchApiError,
    BatchApiUnsupported,
    CustomId,
    InvalidCustomId,
    RequestTooLarge,
    make_custom_id,
    parse_custom_id,
    parse_output,
    run_batch,
    write_chunks,
)
from backend.pipeline.llm_request import BATCH_DISCOUNT, estimate_cost, parse_chat_response
from backend.pipeline.models.llm_responses import ExtractionResult
from backend.pipeline.models.pipeline_parts import page_stem
from backend.pipeline.settings import settings
from backend.pipeline.steps import LlmExtractor
from tests.fake_openai import FakeOpenAI, table_body

# ---------- custom ids ----------


def test_custom_id_round_trip():
    cid = make_custom_id(12, 345, 7)
    assert cid == "12:345:p007"
    assert parse_custom_id(cid) == CustomId("12", "345", 7)
    assert str(parse_custom_id(cid)) == cid


@pytest.mark.parametrize(
    "bad",
    [
        None,
        42,
        "",
        "1:2",
        "1:2:3",
        "1:2:p1",  # page needs 3+ digits
        "1:2:p000",  # pages are 1-based
        "1:2:p001:extra",
        "1:2:p001\n",
        "../etc:2:p001",
        "1;rm -rf:2:p001",
        "a" * 65 + ":2:p001",
        "1:2:p123456",
        "1:2:P001",
    ],
)
def test_malformed_custom_ids_are_rejected(bad):
    with pytest.raises(InvalidCustomId):
        parse_custom_id(bad)


def test_make_custom_id_refuses_ids_it_could_not_parse():
    with pytest.raises(InvalidCustomId):
        make_custom_id("my batch", 1, 1)


# ---------- chunking ----------


def _lines(n: int, size: int):
    for i in range(1, n + 1):
        yield f"b:d:{page_stem(i)}", b"x" * (size - 1) + b"\n"


def test_chunks_split_at_the_byte_limit(tmp_path):
    chunks = write_chunks(_lines(10, 100), tmp_path, max_bytes=350, max_requests=50_000)
    assert [len(c.custom_ids) for c in chunks] == [3, 3, 3, 1]
    assert all(c.size <= 350 for c in chunks)
    assert [c.path.stat().st_size for c in chunks] == [c.size for c in chunks]
    assert [cid for c in chunks for cid in c.custom_ids] == [cid for cid, _ in _lines(10, 100)]


def test_chunk_boundary_is_inclusive(tmp_path):
    chunks = write_chunks(_lines(4, 100), tmp_path, max_bytes=200, max_requests=50_000)
    assert [c.size for c in chunks] == [200, 200]


def test_chunks_split_at_the_request_limit(tmp_path):
    chunks = write_chunks(_lines(5, 10), tmp_path, max_bytes=10**6, max_requests=2)
    assert [len(c.custom_ids) for c in chunks] == [2, 2, 1]


def test_single_request_over_the_limit_raises(tmp_path):
    with pytest.raises(RequestTooLarge, match="b:d:p001"):
        write_chunks(_lines(1, 500), tmp_path, max_bytes=100, max_requests=10)


def test_no_lines_no_chunks(tmp_path):
    assert write_chunks([], tmp_path, 100, 10) == []
    with pytest.raises(ValueError):
        write_chunks([], tmp_path, 0, 10)


# ---------- output parsing ----------


def _ok(cid: str) -> str:
    return json.dumps({"custom_id": cid, "error": None, "response": {"status_code": 200, "body": table_body()}})


def test_parse_output_reads_results_and_errors():
    lines = [
        _ok("1:2:p001"),
        json.dumps(
            {"custom_id": "1:2:p002", "response": {"status_code": 500, "body": {"error": {"message": "overloaded"}}}}
        ),
        json.dumps({"custom_id": "1:2:p003", "response": None, "error": {"code": "batch_expired", "message": "late"}}),
        json.dumps({"custom_id": "1:2:p004", "response": {"status_code": 429}}),
        json.dumps({"custom_id": "1:2:p005", "response": {"status_code": 200, "body": "nope"}}),
        "",
    ]
    results, bad = parse_output("\n".join(lines))
    assert bad == 0
    assert [(r.custom_id.page, r.error) for r in results] == [
        (1, None),
        (2, "HTTP 500: overloaded"),
        (3, "batch_expired: late"),
        (4, "HTTP 429"),
        (5, "response has no body"),
    ]
    assert results[0].body == table_body()


def test_parse_output_skips_unreadable_lines():
    text = "\n".join(
        ["not json", "[1, 2]", json.dumps({"custom_id": "../x:1:p001"}), json.dumps({"no": "id"}), _ok("1:2:p001")]
    )
    results, bad = parse_output(text)
    assert bad == 4
    assert [str(r.custom_id) for r in results] == ["1:2:p001"]


# ---------- client wrapper ----------


def test_unsupported_endpoint_raises_a_typed_error(tmp_path):
    server = FakeOpenAI(unsupported=True)
    path = tmp_path / "c.jsonl"
    path.write_bytes(b"{}\n")
    with pytest.raises(BatchApiUnsupported, match="does not support the Batch API"):
        asyncio.run(BatchApi(server.client()).submit(path))


def test_failed_batch_creation_removes_the_uploaded_file(tmp_path):
    server = FakeOpenAI()
    server.fail_create_batch = True
    path = tmp_path / "c.jsonl"
    path.write_bytes(b"{}\n")
    with pytest.raises(BatchApiError, match="HTTP 500") as err:
        asyncio.run(BatchApi(server.client()).submit(path))
    assert not isinstance(err.value, BatchApiUnsupported)
    assert server.deleted == ["file-1"]


def test_delete_failure_is_only_a_warning(caplog):
    server = FakeOpenAI()
    server.fail_delete = True
    assert asyncio.run(BatchApi(server.client()).delete_file("file-9")) is False
    assert "could not delete remote file file-9" in caplog.text
    assert asyncio.run(BatchApi(server.client()).delete_file(None)) is True


def test_connection_errors_are_wrapped():
    from openai import AsyncOpenAI

    client = AsyncOpenAI(api_key="x", base_url="http://127.0.0.1:9/v1", max_retries=0, timeout=2)
    with pytest.raises(BatchApiError, match="connection failed"):
        asyncio.run(BatchApi(client).retrieve("batch_1"))


# ---------- driver (CLI / benchmark) ----------


@pytest.fixture
def extractor():
    ext = LlmExtractor(settings.llm.model_copy(update={"model_name": "openai/gpt-4o"}))
    ext.setup()
    yield ext
    ext.close()


def _cropped(make_task, name: str, pages: int):
    task = make_task(name=name)
    task.step_dir("cropped").mkdir(parents=True)
    for n in range(1, pages + 1):
        (task.step_dir("cropped") / f"{page_stem(n)}.jpg").write_bytes(b"\xff\xd8" + bytes([n]))
    return task


def test_run_batch_happy_path(extractor, make_task):
    server = FakeOpenAI()
    extractor.client = server.client()
    tasks = [_cropped(make_task, "a", 2), _cropped(make_task, "b", 1)]
    seen = []

    errors = asyncio.run(
        run_batch(extractor, tasks, max_bytes=10**6, max_requests=50_000, poll_interval=0.001, on_status=seen.append)
    )

    assert errors == {}
    assert [j.status for j in seen] == ["in_progress", "completed"]
    (bid,) = server.batches
    lines = server.input_lines(bid)
    assert [line["custom_id"] for line in lines] == ["cli:0:p001", "cli:0:p002", "cli:1:p001"]
    image = tasks[0].step_dir("cropped") / "p001.jpg"
    assert lines[0]["body"] == extractor.request_body(image)  # exactly the realtime body
    assert lines[0]["url"] == "/v1/chat/completions"

    result = ExtractionResult.model_validate_json((tasks[0].step_dir("processed") / "p001.json").read_text())
    assert result.batch_api
    assert result.estimated_cost == pytest.approx(
        estimate_cost("openai", "gpt-4o", 1000, 400) * BATCH_DISCOUNT, abs=1e-6
    )
    assert [r.species for r in result.table.rows] == ["Tannenmeise", "Tannenmeise"]  # ditto resolved
    assert result.table.rows[0].age == "Fd"
    assert (tasks[0].step_dir("processed") / "p001.md").exists() and (
        tasks[1].step_dir("processed") / "p001.csv"
    ).exists()
    # input, output files deleted remotely
    assert set(server.deleted) == {server.batches[bid]["input_file_id"], server.batches[bid]["output_file_id"]}


def test_run_batch_splits_into_several_jobs(extractor, make_task):
    server = FakeOpenAI()
    extractor.client = server.client()
    tasks = [_cropped(make_task, "a", 3)]
    errors = asyncio.run(run_batch(extractor, tasks, max_bytes=10**6, max_requests=2, poll_interval=0.001))
    assert errors == {}
    assert [len(server.input_lines(b)) for b in server.batches] == [2, 1]
    assert len(list(tasks[0].step_dir("processed").glob("*.json"))) == 3


def test_run_batch_records_per_page_errors(extractor, make_task):
    server = FakeOpenAI()
    extractor.client = server.client()

    def respond(cid, body):
        if cid.endswith("p002"):
            return 500, {"error": {"message": "server error"}}
        if cid.endswith("p003"):
            bad = table_body()
            bad["choices"][0]["message"]["content"] = "{}"
            return 200, bad
        return 200, table_body()

    server.respond = respond
    tasks = [_cropped(make_task, "a", 3)]
    errors = asyncio.run(run_batch(extractor, tasks, max_bytes=10**6, max_requests=10, poll_interval=0.001))

    assert errors == {
        "cli:0:p002": "HTTP 500: server error",
        "cli:0:p003": "p003.jpg: output does not match the PageTable schema",
    }
    assert [p.name for p in tasks[0].step_dir("processed").glob("*.json")] == ["p001.json"]


def test_run_batch_expired_job_marks_every_page(extractor, make_task):
    server = FakeOpenAI()
    server.script = ["in_progress", "expired"]
    extractor.client = server.client()
    errors = asyncio.run(
        run_batch(extractor, [_cropped(make_task, "a", 2)], max_bytes=10**6, max_requests=10, poll_interval=0.001)
    )
    assert errors == {"cli:0:p001": "no result (job expired)", "cli:0:p002": "no result (job expired)"}


def test_run_batch_without_pages_sends_nothing(extractor, make_task):
    server = FakeOpenAI()
    extractor.client = server.client()
    assert asyncio.run(run_batch(extractor, [make_task()], max_bytes=100, max_requests=1, poll_interval=0.001)) == {}
    assert server.calls == []


# ---------- cost + job failures ----------


def test_reported_cost_is_used_when_valid_realtime_and_batch():
    usage: dict[str, object] = {"prompt_tokens": 1000, "completion_tokens": 400, "cost": 0.0001}
    body = table_body() | {"usage": usage}
    for batch_api in (False, True):
        r = parse_chat_response(body, model="openai/gpt-4o", label="p", batch_api=batch_api)
        assert (r.estimated_cost, r.cost_reported) == (0.0001, True)
    full = estimate_cost("openai", "gpt-4o", 1000, 400)
    for bad in (None, "0.1", -1, True, float("nan"), float("inf")):
        usage["cost"] = bad
        rt = parse_chat_response(body, model="openai/gpt-4o", label="p")
        batch = parse_chat_response(body, model="openai/gpt-4o", label="p", batch_api=True)
        assert (rt.estimated_cost, rt.cost_reported) == (full, False)
        assert batch.estimated_cost == round(full * BATCH_DISCOUNT, 6) and not batch.cost_reported


def test_failed_job_reason_reaches_the_page_errors(extractor, make_task):
    """A job-level failure (e.g. OpenRouter -> OpenAI rejecting base64 images, seen live) keeps its reason."""
    server = FakeOpenAI()
    server.script = ["failed"]
    extractor.client = server.client()
    errors = asyncio.run(
        run_batch(extractor, [_cropped(make_task, "a", 1)], max_bytes=10**6, max_requests=10, poll_interval=0.001)
    )
    assert errors == {"cli:0:p001": "no result (provider rejected the batch)"}
