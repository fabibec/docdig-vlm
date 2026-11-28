import asyncio
import csv
import io
import logging
import ssl
import time
from pathlib import Path

import truststore
from openai import AsyncOpenAI, DefaultAsyncHttpx2Client
from pydantic import FilePath
from tabulate import tabulate

from backend.pipeline.llm_request import (
    LlmInvalidOutput,
    LlmRefusal,
    build_chat_request,
    encode_image,
    estimate_cost,
    parse_chat_response,
)
from backend.pipeline.models.llm_responses import ExtractionResult, TableRow
from backend.pipeline.models.pipeline_parts import AsyncPipelineStep, PipelineTask, page_stem
from backend.pipeline.settings import LlmSettings, settings

log = logging.getLogger(__name__)

__all__ = ["LlmExtractor", "LlmInvalidOutput", "LlmRefusal", "estimate_cost", "write_result"]


def write_result(out_dir: Path, num: int, result: ExtractionResult) -> None:
    """Write ``pNNN.json`` (the full result) plus ``pNNN.md`` and ``pNNN.csv`` (the rows) into ``out_dir``."""
    stem = page_stem(num)
    (out_dir / f"{stem}.json").write_text(result.model_dump_json(indent=2, ensure_ascii=False), encoding="utf-8")

    rows = result.table.model_dump()["rows"]
    (out_dir / f"{stem}.md").write_text(
        tabulate(rows, headers="keys", tablefmt="pipe", disable_numparse=True),
        encoding="utf-8",
    )

    buf = io.StringIO(newline="")
    writer = csv.DictWriter(buf, fieldnames=list(TableRow.model_fields))  # header even for 0 rows
    writer.writeheader()
    writer.writerows(rows)
    (out_dir / f"{stem}.csv").write_text(buf.getvalue(), encoding="utf-8", newline="")


class LlmExtractor(AsyncPipelineStep):
    """Step 3: ``cropped/pNNN.jpg`` -> ``processed/pNNN.json`` (ExtractionResult) + ``.md``."""

    name = "processed"

    def __init__(self, config: LlmSettings | None = None, concurrency: int | None = None):
        """``config``: endpoint + model (default ``settings.llm``, realtime; pass ``settings.llm_batch`` for the Batch
        API). ``concurrency``: requests per document for the sync ``execute`` (default ``STEP_CONCURRENCY``)."""
        self.config = config or settings.llm
        self.concurrency = concurrency or settings.step_concurrency

    def setup(self):
        ctx = truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        c = self.config

        self._runner: asyncio.Runner | None = None  # sync execute() only; the web app awaits aexecute()
        self.client = AsyncOpenAI(
            base_url=str(c.base_url),
            api_key=c.api_key.get_secret_value(),
            http_client=DefaultAsyncHttpx2Client(verify=ctx, http2=True),
        )

        self.model = c.model_name
        self.provider_id, self.model_ref = c.provider_id, c.model_ref
        self.reasoning_effort = c.reasoning_effort
        self.seed = c.seed
        self.max_completion_tokens = c.max_completion_tokens
        self.prompt = c.prompt_file.read_text(encoding="utf-8")

    def close(self):
        """Sync close (CLI). Inside a running event loop use ``aclose`` instead."""
        runner = self._runner or asyncio.Runner()
        try:
            runner.run(self.client.close())
        finally:
            runner.close()
            self._runner = None

    async def aclose(self):
        await self.client.close()

    _encode_image = staticmethod(encode_image)

    def request_body(self, image: Path) -> dict:
        """The ``/v1/chat/completions`` body for one cropped page (shared by realtime and the Batch API)."""
        return build_chat_request(
            model=self.model,
            prompt=self.prompt,
            image=image,
            reasoning_effort=self.reasoning_effort,
            seed=self.seed,
            max_completion_tokens=self.max_completion_tokens,
        )

    def parse_response(self, body: dict, label: str, batch_api: bool = False, ctx: dict | None = None):
        """A response body (realtime or a Batch API output line) -> ``ExtractionResult``."""
        return parse_chat_response(body, model=self.model, label=label, batch_api=batch_api, ctx=ctx)

    async def _llm_extraction(self, image: FilePath, ctx: dict | None = None) -> ExtractionResult:
        ctx = {**(ctx or {}), "file": image.name, "model": self.model}
        log.debug("LLM request for %s (model %s)", image.name, self.model, extra=ctx)
        completion = await self.client.chat.completions.create(**self.request_body(image))
        return self.parse_response(completion.model_dump(), image.name, ctx=ctx)

    async def _run_all(self, task: PipelineTask, nums: list[int], limiter: asyncio.Semaphore | None = None):
        sem = limiter or asyncio.Semaphore(self.concurrency)
        in_dir, out_dir = task.step_dir("cropped"), task.step_dir(self.name)
        done = 0

        async def bounded(num: int):
            nonlocal done
            ctx = {"pdf": task.input_pdf.name, "step": self.name, "page": num}
            async with sem:
                start = time.perf_counter()
                result = await self._llm_extraction(in_dir / f"{page_stem(num)}.jpg", ctx)
                duration_ms = round((time.perf_counter() - start) * 1000)
            log.info(
                "LLM extracted page %d of %s with %s: %d rows, %d input / %d output tokens, ~$%.6f, %d ms",
                num,
                task.input_pdf.name,
                self.model,
                len(result.table.rows),
                result.input_tokens,
                result.output_tokens,
                result.estimated_cost,
                duration_ms,
                extra={
                    **ctx,
                    "model": self.model,
                    "input_tokens": result.input_tokens,
                    "output_tokens": result.output_tokens,
                    "estimated_cost": result.estimated_cost,
                    "duration_ms": duration_ms,
                },
            )
            write_result(out_dir, num, result)

            done += 1
            task.report(self.name, done, len(nums))

        await asyncio.gather(*(bounded(n) for n in nums))

    async def aexecute(self, task: PipelineTask, limiter: asyncio.Semaphore | None = None):
        """Async variant of ``execute``. ``limiter`` bounds concurrent requests; pass one semaphore to share the
        limit across documents (default: a fresh one with ``STEP_CONCURRENCY`` slots)."""
        task.step_dir(self.name).mkdir(parents=True, exist_ok=True)
        await self._run_all(task, task.page_nums("cropped"), limiter)

    def execute(self, task: PipelineTask):
        if self._runner is None:
            self._runner = asyncio.Runner()
        self._runner.run(self.aexecute(task))
