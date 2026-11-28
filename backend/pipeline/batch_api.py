"""OpenAI Batch API: JSONL input chunks, a typed client wrapper, output parsing, and a driver for the CLI.

Flow: one request line per cropped page (body from ``llm_request.build_chat_request``) -> JSONL chunks of at
most ``LLM_BATCH_MAX_BYTES`` / ``LLM_BATCH_MAX_REQUESTS`` -> one job per chunk -> poll -> result lines -> one
``ExtractionResult`` per line (``llm_request.parse_chat_response`` with the batch discount) -> post-processing
+ ``processed/``.

The client speaks OpenAI's Batch API (``/v1/files`` upload + ``/v1/batches``, output and error files). It uses the
``LLM_BATCH_*`` settings (falling back to ``LLM_*``), see ``settings.LlmSettings``.

``custom_id`` is ``<batch>:<doc>:p<NNN>`` and parsed strictly: a line whose id is malformed or unknown is
ignored (and logged), never written anywhere.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal, Protocol, runtime_checkable

import openai
from openai import AsyncOpenAI

from backend.pipeline.llm_request import LlmInvalidOutput, LlmRefusal, dumps_line
from backend.pipeline.models.llm_responses import ExtractionResult
from backend.pipeline.models.pipeline_parts import PipelineTask, page_stem

log = logging.getLogger(__name__)

JobStatus = Literal[
    "validating", "in_progress", "finalizing", "cancelling", "completed", "failed", "expired", "cancelled"
]
ACTIVE_STATUSES: frozenset[str] = frozenset({"validating", "in_progress", "finalizing", "cancelling"})
TERMINAL_STATUSES: frozenset[str] = frozenset({"completed", "failed", "expired", "cancelled"})

_ID_PART = r"[A-Za-z0-9_-]{1,64}"
CUSTOM_ID_RE = re.compile(rf"({_ID_PART}):({_ID_PART}):p(\d{{3,5}})")  # used with fullmatch


# ---------- errors ----------


class BatchApiError(RuntimeError):
    """A Batch API call failed (HTTP error, connection, unexpected response)."""


class BatchApiUnsupported(BatchApiError):
    """The configured endpoint (``LLM_BASE_URL``) has no Batch API of the selected flavour."""


class InvalidCustomId(ValueError):
    pass


class RequestTooLarge(ValueError):
    """A single request line is larger than the chunk size limit."""


# ---------- custom ids ----------


@dataclass(frozen=True)
class CustomId:
    batch: str
    doc: str
    page: int

    def __str__(self) -> str:
        return f"{self.batch}:{self.doc}:{page_stem(self.page)}"


def make_custom_id(batch: str | int, doc: str | int, page: int) -> str:
    cid = f"{batch}:{doc}:{page_stem(page)}"
    parse_custom_id(cid)  # never send an id we could not read back
    return cid


def parse_custom_id(value: object) -> CustomId:
    if not isinstance(value, str) or not (m := CUSTOM_ID_RE.fullmatch(value)):
        raise InvalidCustomId(f"invalid custom_id {str(value)[:80]!r}")
    page = int(m.group(3))
    if page < 1:
        raise InvalidCustomId(f"invalid page in custom_id {value!r}")
    return CustomId(m.group(1), m.group(2), page)


# ---------- input chunks ----------


@dataclass
class Chunk:
    path: Path
    custom_ids: list[str] = field(default_factory=list)
    size: int = 0


def write_chunks(lines: Iterable[tuple[str, bytes]], directory: Path, max_bytes: int, max_requests: int) -> list[Chunk]:
    """Stream ``(custom_id, jsonl line)`` pairs into ``directory/chunk-NNN.jsonl`` files.

    A chunk is closed before it would exceed ``max_bytes`` or ``max_requests``. A single line larger than
    ``max_bytes`` raises ``RequestTooLarge`` (the Batch API would reject the whole file).
    """
    if max_bytes < 1 or max_requests < 1:
        raise ValueError("max_bytes and max_requests must be positive")
    chunks: list[Chunk] = []
    current: Chunk | None = None
    out = None
    try:
        for cid, line in lines:
            if len(line) > max_bytes:
                raise RequestTooLarge(f"request {cid} is {len(line)} bytes, more than the {max_bytes} byte limit")
            if current is None or current.size + len(line) > max_bytes or len(current.custom_ids) >= max_requests:
                if out is not None:
                    out.close()
                current = Chunk(directory / f"chunk-{len(chunks) + 1:03d}.jsonl")
                chunks.append(current)
                out = current.path.open("wb")
            assert out is not None
            out.write(line)
            current.size += len(line)
            current.custom_ids.append(cid)
    finally:
        if out is not None:
            out.close()
    return chunks


# ---------- output ----------


@dataclass
class LineResult:
    custom_id: CustomId
    body: dict[str, Any] | None  # the chat completion body (status 200)
    error: str | None  # why this request failed


def _line_error(obj: dict[str, Any]) -> str | None:
    if err := obj.get("error"):
        if isinstance(err, dict):
            return f"{err.get('code') or 'error'}: {str(err.get('message') or '')[:500]}".strip()
        return str(err)[:500]
    response = obj.get("response")
    if not isinstance(response, dict):
        return "line has no response"
    status = response.get("status_code")
    if status != 200:
        body = response.get("body")
        message = ""
        if isinstance(body, dict) and isinstance(body.get("error"), dict):
            message = str(body["error"].get("message") or "")[:500]
        return f"HTTP {status}" + (f": {message}" if message else "")
    if not isinstance(response.get("body"), dict):
        return "response has no body"
    return None


def parse_output(text: str, ctx: dict | None = None) -> tuple[list[LineResult], int]:
    """Parse an output or error file. Returns the results and the number of unreadable lines (skipped)."""
    results: list[LineResult] = []
    bad = 0
    for n, raw in enumerate(text.splitlines(), 1):
        if not raw.strip():
            continue
        try:
            obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ValueError("line is not an object")
            cid = parse_custom_id(obj.get("custom_id"))
        except (ValueError, InvalidCustomId) as e:
            bad += 1
            log.warning("skipping Batch API output line %d: %s", n, e, extra={**(ctx or {}), "line": n})
            continue
        error = _line_error(obj)
        body = None if error else obj["response"]["body"]
        results.append(LineResult(cid, body, error))
    return results, bad


# ---------- client ----------


@dataclass
class BatchJob:
    id: str
    status: str
    input_file_id: str
    output_file_id: str | None = None
    error_file_id: str | None = None
    total: int = 0
    completed: int = 0
    failed: int = 0
    errors: list[str] = field(default_factory=list)

    @property
    def active(self) -> bool:
        return self.status in ACTIVE_STATUSES

    @classmethod
    def from_api(cls, b: Any) -> BatchJob:
        counts = getattr(b, "request_counts", None)
        errors = [
            str(getattr(e, "message", e))[:300] for e in (getattr(getattr(b, "errors", None), "data", None) or [])
        ]
        return cls(
            id=b.id,
            status=str(b.status),
            input_file_id=b.input_file_id,
            output_file_id=b.output_file_id,
            error_file_id=b.error_file_id,
            total=getattr(counts, "total", 0) or 0,
            completed=getattr(counts, "completed", 0) or 0,
            failed=getattr(counts, "failed", 0) or 0,
            errors=errors,
        )


def _wrap(what: str, exc: Exception) -> BatchApiError:
    if isinstance(exc, openai.APIStatusError):
        status = exc.status_code
        if status in (404, 405, 501):
            return BatchApiUnsupported(
                f"{what}: the LLM endpoint does not support the Batch API (/v1/files, /v1/batches; HTTP {status})"
            )
        message = re.sub(r"^Error code: \d+ - ", "", str(exc.message))  # the SDK's prefix repeats the status
        return BatchApiError(f"{what}: HTTP {status}: {message[:300]}")
    if isinstance(exc, openai.APIConnectionError):
        return BatchApiError(f"{what}: connection failed ({type(exc).__name__})")
    return BatchApiError(f"{what}: {type(exc).__name__}: {str(exc)[:300]}")


class BatchApi:
    """OpenAI's Batch API: requests are uploaded as a JSONL file (``/v1/files``), then ``/v1/batches``.

    Every failure is a ``BatchApiError``.
    """

    def __init__(self, client: AsyncOpenAI):
        self.client = client

    async def submit(self, path: Path, metadata: dict[str, str] | None = None) -> BatchJob:
        """Upload one JSONL chunk and start a batch job on it. The file is removed again if the job can't start."""
        try:
            file = await self.client.files.create(file=path, purpose="batch")
        except openai.OpenAIError as e:
            raise _wrap("upload", e) from e
        try:
            batch = await self.client.batches.create(
                input_file_id=file.id,
                endpoint="/v1/chat/completions",
                completion_window="24h",
                metadata=metadata or None,
            )
        except openai.OpenAIError as e:
            await self.delete_file(file.id)
            raise _wrap("create batch", e) from e
        return BatchJob.from_api(batch)

    async def retrieve(self, batch_id: str) -> BatchJob:
        try:
            return BatchJob.from_api(await self.client.batches.retrieve(batch_id))
        except openai.OpenAIError as e:
            raise _wrap("retrieve batch", e) from e

    async def cancel(self, batch_id: str) -> BatchJob:
        try:
            return BatchJob.from_api(await self.client.batches.cancel(batch_id))
        except openai.OpenAIError as e:
            raise _wrap("cancel batch", e) from e

    async def results(self, job: BatchJob) -> list[str]:
        """The finished job's result lines as JSONL texts (output file, then error file)."""
        return [await self.download(f) for f in (job.output_file_id, job.error_file_id) if f]

    async def cleanup(self, job: BatchJob) -> None:
        """Best effort: delete everything stored remotely for ``job`` (warnings only)."""
        for file_id in (job.input_file_id, job.output_file_id, job.error_file_id):
            await self.delete_file(file_id)

    async def download(self, file_id: str) -> str:
        try:
            content = await self.client.files.content(file_id)
        except openai.OpenAIError as e:
            raise _wrap("download", e) from e
        return content.text

    async def delete_file(self, file_id: str | None) -> bool:
        """Best effort: log a warning and return False on failure."""
        if not file_id:
            return True
        try:
            await self.client.files.delete(file_id)
        except openai.OpenAIError as e:
            log.warning("could not delete remote file %s: %s", file_id, _wrap("delete", e), extra={"file_id": file_id})
            return False
        return True


# ---------- driver (CLI + benchmark) ----------


@runtime_checkable
class BatchExtractor(Protocol):
    """What the driver needs from ``LlmExtractor`` (structural, so tests can pass a fake)."""

    model: str
    client: AsyncOpenAI

    def request_body(self, image: Path) -> dict: ...

    def parse_response(
        self, body: dict, label: str, batch_api: bool = False, ctx: dict | None = None
    ) -> ExtractionResult: ...


def store_line(extractor: BatchExtractor, task: PipelineTask, line: LineResult, ctx: dict | None = None) -> str | None:
    """Turn one output line into ``processed/pNNN.*`` (post-processed). Returns an error message or None."""
    from backend.pipeline.steps.llm_postprocessor import finalize_page

    if line.error is not None:
        return line.error
    assert line.body is not None
    try:
        result = extractor.parse_response(line.body, f"{page_stem(line.custom_id.page)}.jpg", batch_api=True, ctx=ctx)
    except (LlmRefusal, LlmInvalidOutput) as e:
        return str(e)
    finalize_page(task.step_dir("processed"), line.custom_id.page, result, cropped_dir=task.step_dir("cropped"))
    return None


async def run_batch(
    extractor: BatchExtractor,
    tasks: list[PipelineTask],
    *,
    max_bytes: int,
    max_requests: int,
    poll_interval: float,
    api: BatchApi | None = None,
    on_status: Callable[[BatchJob], None] | None = None,
) -> dict[str, str]:
    """Send every cropped page of ``tasks`` through the Batch API and write the results (blocking until done).

    Returns ``{custom_id: error}`` for pages without a result. Remote data is deleted afterwards (best effort).
    """
    api = api or BatchApi(extractor.client)
    by_id: dict[str, tuple[PipelineTask, int]] = {}
    for d, task in enumerate(tasks):
        for num in task.page_nums("cropped"):
            by_id[make_custom_id("cli", d, num)] = (task, num)
    if not by_id:
        return {}

    def lines():
        for cid, (task, num) in by_id.items():
            yield cid, dumps_line(cid, extractor.request_body(task.step_dir("cropped") / f"{page_stem(num)}.jpg"))

    errors: dict[str, str] = {}
    with tempfile.TemporaryDirectory(prefix="docdig-batch-") as tmp:
        chunks = await asyncio.to_thread(write_chunks, lines(), Path(tmp), max_bytes, max_requests)
        jobs = []
        for chunk in chunks:
            job = await api.submit(chunk.path, {"source": "docdig-cli"})
            log.info("submitted batch job %s (%d requests)", job.id, len(chunk.custom_ids), extra={"job": job.id})
            jobs.append((job, chunk))

    for job, chunk in jobs:
        while job.active:
            await asyncio.sleep(poll_interval)
            job = await api.retrieve(job.id)
            if on_status:
                on_status(job)
        seen: set[str] = set()
        for text in await api.results(job):
            results, _ = parse_output(text, {"job": job.id})
            for line in results:
                cid = str(line.custom_id)
                if cid not in by_id or cid not in chunk.custom_ids:
                    log.warning("ignoring unknown custom_id %s in job %s", cid, job.id, extra={"job": job.id})
                    continue
                seen.add(cid)
                task, _num = by_id[cid]
                if err := await asyncio.to_thread(store_line, extractor, task, line, {"job": job.id}):
                    errors[cid] = err
        reason = "; ".join(job.errors) or f"job {job.status}"  # e.g. the provider's reason for a failed job
        for cid in chunk.custom_ids:
            if cid not in seen:
                errors[cid] = f"no result ({reason})"
        await api.cleanup(job)
    return errors
