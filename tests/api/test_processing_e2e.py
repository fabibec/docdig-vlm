"""End-to-end: the real raw + cropped steps (pdftoppm, OpenCV) in threads, a fake LLM step on the loop."""

import asyncio

import pytest

from backend.api.enums import DocStatus
from backend.api.models import Doc, Page
from backend.api.processing import Processor
from backend.pipeline import Pipeline
from backend.pipeline.models.llm_responses import ExtractionResult, PageTable
from backend.pipeline.models.pipeline_parts import PipelineTask, page_stem
from backend.pipeline.steps import ImgExtractor, LlmPostprocessor, TableExtractor, TableOrientationDetector
from tests.api.test_processing import FakeLlmStep, _row, _run
from tests.pipeline.helpers import HAS_PDFTOPPM, SAMPLE_PDF


class WritingLlm(FakeLlmStep):
    """Writes one result per real crop (keeps the real geometry)."""

    async def aexecute(self, task: PipelineTask, limiter=None) -> None:
        task.step_dir("processed").mkdir(parents=True, exist_ok=True)
        nums = task.page_nums("cropped")
        for i, n in enumerate(nums, 1):
            async with limiter or asyncio.Semaphore(1):
                r = ExtractionResult(
                    source="fake",
                    table=PageTable(rows=[_row(1, species="Pica pica", weight_g="12")], page_confidence=0.9),
                    input_tokens=1,
                    output_tokens=1,
                    estimated_cost=0.001,
                )
            (task.step_dir("processed") / f"{page_stem(n)}.json").write_text(r.model_dump_json())
            task.report(self.name, i, len(nums))


@pytest.mark.skipif(not HAS_PDFTOPPM or not SAMPLE_PDF.exists(), reason="needs pdftoppm and the sample scan")
def test_real_cpu_steps_then_fake_llm(api, factory):
    batch = factory.batch(slug="e2e")
    doc = factory.doc(batch, "scan.pdf")
    (api.batches_dir / "e2e" / doc.slug / "input" / "scan.pdf").write_bytes(SAMPLE_PDF.read_bytes())

    def pipeline():
        return (
            Pipeline()
            .add_step(ImgExtractor())
            .add_step(TableExtractor())
            .add_step(TableOrientationDetector())
            .add_step(WritingLlm([]))
            .add_step(LlmPostprocessor())
        )

    proc = Processor(cpu_concurrency=2, llm_concurrency=4, pipeline_factory=pipeline)
    _run(api, proc, doc.id)

    stored = factory.get(Doc, doc.id)
    assert stored.status is DocStatus.done, stored.error
    doc_dir = api.batches_dir / "e2e" / doc.slug
    assert (doc_dir / "cropped" / "p001.geom.json").exists()
    (page,) = [p for p in factory.all(Page, doc_id=doc.id) if p.num == 1]
    assert len(page.col_bounds) == 12
    steps = {e.progress.step.value for e in api.events if e.type == "doc.status" and e.progress}
    assert {"raw", "cropped", "processed"} <= steps
