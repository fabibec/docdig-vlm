"""Pipeline CLI.

Examples:
    uv run python -m backend.pipeline run data/input/scan.pdf -o data/output
    uv run python -m backend.pipeline run data/input/scan.pdf -o data/output --steps cropped,processed
    uv run python -m backend.pipeline run data/input/scan.pdf -o data/output --page 2 --steps cropped --draw-rows
    uv run python -m backend.pipeline run data/input/ -o data/output --batch-api   # OpenAI Batch API, 50% price
"""

import argparse
import asyncio
import sys
import time
from pathlib import Path

from backend.logging_config import setup_logging
from backend.pipeline import STEP_NAMES, Pipeline, PipelineTask, build_pipeline
from backend.pipeline.batch_api import BatchApiError, BatchJob, run_batch
from backend.pipeline.settings import settings
from backend.pipeline.steps import LlmExtractor


def _steps(value: str) -> list[str]:
    steps = [s.strip() for s in value.split(",") if s.strip()]
    allowed = [*STEP_NAMES, "ocr", "tesseract"]
    if bad := [s for s in steps if s not in allowed]:
        raise argparse.ArgumentTypeError(f"unknown step(s) {bad}, choose from {allowed}")
    return steps


def _progress(step: str, page: int, pages: int) -> None:
    print(f"  [{step:>9}] page {page}/{pages}", flush=True)


def cmd_run(args: argparse.Namespace) -> int:
    pdfs = [p for src in args.inputs for p in (sorted(src.glob("*.pdf")) if src.is_dir() else [src])]
    if not pdfs:
        print("no PDFs found", file=sys.stderr)
        return 1

    steps = args.steps or STEP_NAMES
    if args.batch_api:
        if "processed" not in steps or {"ocr", "tesseract"} & set(steps):
            print("--batch-api needs the processed step (and no OCR step)", file=sys.stderr)
            return 2
        return _run_batch_api(args, pdfs, steps)
    # Only set up what runs (the LLM step needs API credentials, OCR a GPU).
    pipeline = build_pipeline(draw_rows=args.draw_rows, ocr="ocr" in steps, tesseract="tesseract" in steps).setup(
        only=steps
    )
    try:
        for pdf in pdfs:
            out = args.output / pdf.stem
            print(f"{pdf} -> {out}")
            t0 = time.perf_counter()
            task = PipelineTask(input_pdf=pdf, output_directory=out, pages=args.page, on_progress=_progress)
            result = pipeline.run(task, only=steps)
            print(f"  done in {time.perf_counter() - t0:.1f}s, {len(result.pages)} page(s) complete")
    finally:
        pipeline.close(only=steps)
    return 0


def _job_status(job: BatchJob) -> None:
    print(f"  [batch-api] {job.id}: {job.status}, {job.completed}/{job.total} done, {job.failed} failed", flush=True)
    for error in job.errors:
        print(f"  [batch-api] {job.id}: {error}", file=sys.stderr, flush=True)


def _run_batch_api(args: argparse.Namespace, pdfs: list[Path], steps: list[str]) -> int:
    """Local steps per PDF, then every cropped page of all PDFs in one (chunked) Batch API submission.

    The batch requests use ``LLM_BATCH_*`` (falling back to ``LLM_*``)."""
    local = [s for s in steps if s != "processed"]
    pipeline = build_pipeline(draw_rows=args.draw_rows).setup(only=local)
    extractor = LlmExtractor(settings.llm_batch)
    extractor.setup()
    tasks = []
    try:
        for pdf in pdfs:
            task = PipelineTask(
                input_pdf=pdf, output_directory=args.output / pdf.stem, pages=args.page, on_progress=_progress
            )
            print(f"{pdf} -> {task.output_directory}")
            Pipeline.run_steps(task, [s for s in pipeline.steps if s.name in local])
            tasks.append(task)
        print(f"submitting {sum(len(t.page_nums('cropped')) for t in tasks)} page(s) to the Batch API", flush=True)
        try:
            errors = asyncio.run(
                run_batch(
                    extractor,
                    tasks,
                    max_bytes=settings.batch.max_bytes,
                    max_requests=settings.batch.max_requests,
                    poll_interval=settings.batch.poll_interval_seconds,
                    on_status=_job_status,
                )
            )
        except BatchApiError as e:
            print(f"Batch API failed: {e}", file=sys.stderr)
            return 1
    finally:
        pipeline.close(only=local)
        extractor.close()
    for cid, err in sorted(errors.items()):
        print(f"  [batch-api] {cid}: {err}", file=sys.stderr)
    return 1 if errors else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m backend.pipeline", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run the pipeline on PDFs (files or folders)")
    run.add_argument("inputs", nargs="+", type=Path)
    run.add_argument(
        "-o",
        "--output",
        type=Path,
        default=Path("data/output"),
        help="output root; each PDF gets <output>/<pdf stem>/ (default: data/output)",
    )
    run.add_argument(
        "--steps",
        type=_steps,
        default=None,
        help=f"comma separated subset of {STEP_NAMES} (+ ocr, tesseract); missing inputs are read from disk",
    )
    run.add_argument("--page", type=int, action="append", help="1-based page number, repeatable (default: all pages)")
    run.add_argument(
        "--draw-rows", action="store_true", help="write cropped/grid/pNNN.jpg with detected rows and columns"
    )
    run.add_argument(
        "--batch-api",
        action="store_true",
        help="send the LLM step through the OpenAI Batch API (50%% price, results within 24 h; blocks while polling)",
    )
    run.set_defaults(func=cmd_run)

    args = parser.parse_args(argv)
    setup_logging()
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
