# Backend

## Pipeline (`backend/pipeline`)

Standalone, no web dependencies. `build_pipeline()` in `__init__.py` assembles the default steps:

| Step | Class | Reads | Writes |
|---|---|---|---|
| `raw` | `ImgExtractor` | input PDF | `raw/pNNN.jpg` |
| `cropped` | `TableExtractor` | `raw/` | `cropped/pNNN.jpg`, `cropped/pNNN.geom.json`, `cropped/outlines/`, optional `cropped/grid/` |
| `cropped` | `TableOrientationDetector` | `raw/`, `cropped/pNNN.geom.json` | rotates `raw/pNNN.jpg` upright and re-runs the table extraction (see below) |
| `processed` | `LlmExtractor` | `cropped/` | `processed/pNNN.json` (`ExtractionResult`, incl. `estimated_cost`), `processed/pNNN.md`, `processed/pNNN.csv` |
| `processed` | `LlmPostprocessor` | `processed/pNNN.json` | rewrites the three `processed/` files with rows aligned and ditto marks resolved (see below) |
| `ocr` (optional) | `OcrExtractor` | `cropped/` | `ocr/pNNN.md`. Ovis OCR via a local `llama-server` (`lib/`, models in `models/`). |
| `tesseract` (optional) | `TesseractExtractor` | `cropped/` | `tesseract/pNNN.md`. Experimental cell-by-cell OCR for the newer 74-box form. |

- `PipelineTask` describes one PDF: output folder, optional page filter and `on_progress(step, page, pages)` callback.
- `Pipeline.run(task, only=[...])` returns a `DocResult`: per page, the geometry, the LLM `PageTable` and the
  LLM cost.
- **Cost:** what the provider billed (`usage.cost`, which OpenRouter always sends) when it is in the response,
  realtime and batch alike (`ExtractionResult.cost_reported = true`). Otherwise an estimate from the token
  counts via `genai-prices`, × 0.5 for batch lines (OpenAI reports no cost). The field keeps its old name,
  `estimated_cost`. Live check 2026-11-28 (luna via OpenRouter, one page): $0.002189 billed vs. $0.002078 estimated.

**LLM settings** (`settings.py`): `LlmSettings` is one endpoint + model (`LLM_BASE_URL`, `LLM_API_KEY` (secret),
`LLM_MODEL_NAME` (`provider/model`), `LLM_REASONING_EFFORT`, `LLM_SEED`, `LLM_PROMPT_FILE`,
`LLM_MAX_COMPLETION_TOKENS` (default 10,000, reasoning tokens included; a page that hits it fails with
`finish_reason=length`)). `settings.llm` is the
realtime one. `settings.llm_batch` is the same with every `LLM_BATCH_*` that is set (or non-empty) put in its
place, so e.g. `LLM_BATCH_MODEL_NAME` alone changes only the model. If `LLM_BATCH_BASE_URL` points to another
host, `LLM_BATCH_API_KEY` is required (startup error otherwise): the realtime key is never sent elsewhere.
`LlmExtractor(config)` gets only its `LlmSettings`; the web app builds a second one for batches only when
`LLM_BATCH_*` is set, otherwise it reuses the pipeline's LLM step.
The Batch API's own limits are `LLM_BATCH_MAX_BYTES`, `LLM_BATCH_MAX_REQUESTS` and `LLM_BATCH_POLL_INTERVAL_SECONDS`
(no realtime counterpart; setting only these doesn't count as an override).
- `LlmExtractor` is an `AsyncPipelineStep`: `execute(task)` for sync callers (CLI, benchmark),
  `await aexecute(task, limiter)` inside an event loop (the web app passes its shared LLM semaphore).
- `build_pipeline(ocr=…, tesseract=…)`: the OCR steps need the `ocr` dependency group and are imported lazily.
  When one of them is enabled, the LLM step is left out.
- The LLM is called through the OpenAI client against any compatible endpoint (`LLM_BASE_URL`, e.g. OpenRouter).
  The prompt is `data/prompts/llm_prompt.txt`.
- `llm_request.py` is the only place that builds a request and reads a response. `build_chat_request()` returns
  the `/v1/chat/completions` body (model, prompt, base64 crop, `PageTable` as a strict JSON schema).
  `parse_chat_response()` turns a response body into an `ExtractionResult`. It raises `LlmRefusal` or
  `LlmInvalidOutput` (cut off, filtered, or not matching the schema). Realtime calls and Batch API output lines
  both go through these two functions.
- `llm_postprocessor.postprocess_result()` / `finalize_page()` apply the post-processing rules to any
  `ExtractionResult` and write `processed/pNNN.{json,md,csv}`, no matter where the result came from.

**OpenAI Batch API** (`batch_api.py`, shared by the CLI, the benchmark and the web app):
- One JSONL line per cropped page: `{"custom_id": "<batch>:<doc>:p<NNN>", "method": "POST", "url":
  "/v1/chat/completions", "body": …}`. `custom_id` is parsed strictly (`[A-Za-z0-9_-]{1,64}` parts, page ≥ 1).
  Output lines with a malformed or unknown id are skipped and logged.
- `write_chunks()` streams the lines into files on disk and starts a new chunk before `LLM_BATCH_MAX_BYTES`
  (default 150 MB) or `LLM_BATCH_MAX_REQUESTS` (50,000) would be exceeded. OpenAI's limits are 200 MB / 50,000.
  Each chunk becomes its own OpenAI job.
- `BatchApi` wraps `/v1/files` and `/v1/batches` (OpenAI's Batch API: upload the chunk, create the job, read
  the output and error file, cancel, delete the files). Every failure is a `BatchApiError`. An endpoint without
  them (HTTP 404/405/501) raises `BatchApiUnsupported`. Deleting remote files is best effort (a warning).
- The batch requests use the `LLM_BATCH_*` settings (see *LLM settings* below), e.g. OpenAI directly while
  realtime goes through OpenRouter. **OpenRouter's own Batch API is not supported:** it takes the requests inline
  instead of as a file, and for `openai/gpt-6-luna` it rejects base64 images (tested 2026-11-28: "Only public
  http(s) image URLs are supported in batch"). Sending the crops as public URLs is not an option for these forms.
- `run_batch()` is the blocking driver for the CLI and the benchmark: submit, poll every
  `LLM_BATCH_POLL_INTERVAL_SECONDS`, write the results, delete the remote files, and return the per-page errors.
- CLI: `uv run python -m backend.pipeline run <pdfs> --batch-api` runs `raw` + `cropped` per PDF, then sends
  every page of every PDF in one submission and waits. Benchmark: `uv run -m benchmark run --model … --batch-api`.

**Orientation** (`TableOrientationDetector`, registered under the step name `cropped`, so `--steps cropped`
includes it):
- Sideways (90°/270°): more columns than rows and a landscape crop. The position of the tallest "row" (the wide
  species column) decides the direction.
- Upside-down (180°): portrait crop with the wide column on the right, or the header in the lower half.
- The corrected `raw/pNNN.jpg` is written back and the crop + geometry are regenerated, so later steps only
  ever see upright pages.

**Post-processing** (`LlmPostprocessor`, step name `processed`, runs right after the LLM):
- Row alignment (`row_alignment.py`, runs first). A form can start with empty rows, and the LLM sometimes
  skips them: the first written row becomes row 1 and the end is padded with made-up ring numbers. The step
  finds the rows with handwriting on the cropped image (ink in the cells, away from the grid lines; the
  printed digit in the ring column is ignored). It then shifts the LLM rows as one block so they line up.
  It only shifts when that matches at least 3 more rows and 90% of all rows, and never drops a row with
  bird data. Uncertainties move with their rows. Pages of another layout (not 12 column lines) or without a
  crop are skipped. Moved rows are recorded with rule `rows` (column `row_number`), dropped ring numbers
  with column `ring_no`.
- Ditto marks in the species and age columns that the LLM copied instead of resolving (`ll`, `II`, `"`, `u`,
  `〃`, `dito`, `do.` …) are replaced by the nearest value above in the same column. `1` and `11` count only
  in species (age codes can be digits). Other columns are left alone: there the marks can be real values
  (weight `11`), and date/time are already carried over by the LLM.
- Old age codes are converted: `dj` → `Fd`, `ad` → `Fnd` (any case, trailing dots ignored). The LLM schema
  asks for this too; the step catches what the LLM missed.
- The LLM carries date and time down into every row. In rows without a bird measured (no sex, age, wing or
  weight, e.g. "Ring verloren" or empty rows) a date/time equal to the value above is cleared again. A
  different value was written on the form and stays.
- Every change is stored in `ExtractionResult.postprocessed` (row, column, original, new value, rule).
  Running the step again changes nothing.

**Geometry** (`PageGeometry`) is in pixels of the cropped image:
- `header`: (y0, y1) of the header row
- `row_bounds[n-1]`: (y0, y1) of data row *n*
- `col_bounds`: x of every vertical grid line (12 lines for the 11 printed columns)
- `raw_transform`: maps cropped pixels to pixels of the original page (`raw/pNNN.jpg`), as an SVG matrix
  `(a, b, c, d, e, f)`. It adds the crop offset back and undoes the deskew rotation. `raw_size` is the size of the
  original image. Both are `None` in geometry files written before this existed.

Lines closer than 0.75 × the median row height are dropped (`drop_spurious_lines`). This catches crossed-out rows and underlined handwriting.

## Web app (`backend/api`)

| Module | Purpose |
|---|---|
| `app.py` | FastAPI app, lifespan (DB + processor), `/api` router, access log, SPA fallback |
| `config.py` | `Settings` (env prefix `WEB_`) |
| `db.py`, `models.py` | async SQLite (WAL) + SQLModel tables `Batch`, `Doc`, `Page`, `Row`, `Flag` |
| `schemas.py`, `enums.py` | every request/response + WS event model |
| `processing.py` | runs the pipeline in-process (bounded asyncio), persistence, events |
| `batch_jobs.py` | OpenAI Batch API mode: submission, poller, result unpacking, cancel |
| `migrations/` | Alembic environment + revisions (`versions/`), applied by `init_db()` on startup |
| `flags.py` | LLM uncertainties + plausibility rules → flags |
| `queries.py` | shared read helpers / schema builders |
| `storage.py` | `ArtifactStore`, the only owner of absolute paths, plus Nextcloud hook points |
| `auth.py` | `current_user` dependency (local user for now) |
| `hub.py`, `routes/` | WebSocket fan-out, HTTP routes |

### Processing

```mermaid
flowchart LR
  API["FastAPI (1 Granian worker)"] -- "1 asyncio task per doc" --> CPU["raw + cropped<br/>to_thread, CPU semaphore"]
  CPU --> LLM["processed<br/>async, LLM semaphore"]
  CPU -- progress --> Hub["WS hub"]
  LLM -- progress --> Hub
  LLM -- "DocResult" --> API -- "only writer" --> DB[("SQLite")]
```

- Everything runs in the API process; there is no process pool and no IPC. The pipeline is built once at startup.
- One asyncio task per document. The sync steps (`raw`: pdftoppm, `cropped`: OpenCV) run in a thread via
  `asyncio.to_thread`. At most `WEB_CPU_CONCURRENCY` of them run at once; both release the GIL for the heavy work.
- The LLM step is async (`AsyncPipelineStep.aexecute`). All pages of a doc are sent at once, but at most
  `WEB_LLM_CONCURRENCY` requests are in flight over all documents.
- A doc stays `queued` until it gets its first CPU slot, then becomes `processing`.
- Progress from the step threads is handed to the event loop in order and broadcast as `doc.status`.
- Shutdown cancels the running tasks. A step already running in a thread finishes its current work, but nothing is persisted.

#### Batch API mode

`POST /batches` takes `processing_mode` (`realtime`, the default, or `batch`). In `batch` mode
(`batch_jobs.py`):

```mermaid
flowchart LR
  U[upload] --> C["raw + cropped<br/>(CPU semaphore)"]
  C --> R{all docs of the<br/>batch cropped?}
  R -- yes --> J["JSONL chunks<br/>/v1/files + /v1/batches"]
  J --> DB[("openai_batch_jobs")]
  P["poller<br/>every LLM_BATCH_POLL_INTERVAL_SECONDS"] --> DB
  P -- completed / expired / failed --> O["download output + error file<br/>post-process, processed/"]
  O --> D["persist doc, delete remote files"]
```

- Every doc runs `raw` + `cropped` right away, so previews and crops are there at once. The batch is submitted
  when no doc of it is still `queued` or in its local steps. A doc that fails locally doesn't hold the batch up.
- While OpenAI works, the docs stay `processing`. `BatchOut.batch_jobs` has status and request counts per job,
  and every change broadcasts `batch.updated`.
- A finished job is collected: each output line is parsed, post-processed and written to `processed/`.
  Failed lines (error file, non-200 status, invalid output) and pages without any line become per-page errors.
  A doc is persisted once every job with one of its pages is collected. Pages without a result are listed in
  `Doc.error`; the doc only becomes `error` if no page has a result.
- Page cost is the cost the provider reports for the line, otherwise the token price × 0.5 (`BATCH_DISCOUNT`).
  `Doc.total_cost` is the sum as usual.
- **Restarts:** jobs survive in SQLite. On startup their docs are not re-queued, and the poller resumes every
  job with `collected_at` null. Collecting again after a crash is safe: docs that already left `processing`
  are not persisted again, so reviewer edits stay.
- **Errors:** an endpoint without the Batch API (`BatchApiUnsupported`), a failed upload, or a pipeline without
  an LLM step marks the affected docs `error` with the reason. The poller keeps running and retries failed
  polls on the next tick.
- **Delete:** deleting a batch cancels its active jobs (best effort). Their results are dropped and the remote
  files deleted.
- After a job, the main process replaces the doc's pages, rows and flags. The status becomes `review` (open flags), `done`, or `error`.
- Each page stores its `estimated_cost`; `Doc.total_cost` is the sum over the pages.
- On startup, docs left in `processing` are re-queued.

### Data rules

- `Row.values` holds the machine output and is never changed. Human edits go to `Row.corrections`. The API always returns the merged values.
- Resolving is per row: `POST /api/docs/{slug}/page/{num}/rows/{idx}/resolve` stores the changed cells and resolves every open flag of that row. A value equal to the machine value removes the correction, so sending a row's previous values restores it exactly (that is how undo works).
- `Doc.open_flags` and `Doc.status` (`review` ⇄ `done`) are recomputed by `queries.refresh_doc_flags` after every flag change.
- **Page metadata:** every page has a ringer, a year and (newer forms only) the first ring number from the box at
  the bottom right. Ringer and year are required.
  - The upload can set a ringer, year and first ring number for the whole batch (`Batch.ringer` / `year` /
    `first_ring_no`). They are copied into every page when it is persisted; ringer + year count as confirmed.
  - A page without a ringer or year gets one `meta_missing` rule flag (row `0`, no column). So the doc stays in
    `review` until a reviewer enters them with `PUT /docs/{slug}/page/{num}/meta`, which resolves that flag.
  - Row and page resolves never resolve it. `POST …/page/{num}/resolve` returns `409` while the page has no ringer or year.
  - Year: 1900 to the current year. Ringer: 1–120 chars, first ring number: up to 40 chars (blank = none).
- `processed` artifacts are rendered from the DB, so the markdown includes corrections.
- **Batch deletion is soft:** `DELETE /batches/{slug}` sets `Batch.deleted_at` and cancels in-flight OpenAI batch jobs. Deleted batches disappear from every listing, the review queue and the doc routes (404), but their files stay on disk and the DB rows remain.
- **Renaming:** a batch rename only changes `Batch.name` (the slug stays). A doc rename changes `Doc.filename` and renames the input PDF on disk; `.pdf` is appended if missing and the name must be unique within the batch (409). Docs that are `queued` or `processing` can't be renamed (409), because the worker reads the input file.
- `PageRows.column_x` maps each column key to its x-range in the cropped image (`additional_remark` spans the last 3 printed columns). See `COLUMN_GRID_SPAN` in `enums.py`.
- `PageRows.raw` tells the frontend where the table lies on the original page, so highlights can be drawn there too.
  Pages processed before migration `0003` have no transform yet. The first `GET …/rows` for such a page runs the
  table detection again on the stored original image (CPU only, no LLM, in a temp dir; `raw_frame.py`). The result
  is saved only if the detected crop has the stored width and height (±2 px). Otherwise `raw` stays `null`, the
  original is shown without highlights, and the page is not tried again until the next restart.

### Flags

| Source | Created from | Fields |
|---|---|---|
| `llm` | every `Uncertainty` with a row number. The printed header (e.g. "Espèce") is mapped to a column key in `flags.HEADER_KEYS`. | `message` = reason, `suggestion` = best guess, `confidence`, `params.value` = value read |
| `rule` | non-empty cells: `not_a_number`, `weight_out_of_range` (2–2000 g), `wing_out_of_range` (20–700 mm), `time_format` (H:MM). Pages: `meta_missing` (row `0`, see *Page metadata*) | `code` + `params` for the frontend translations, English `message` fallback |
| `user` | a reviewer note via `POST /docs/{slug}/flags`, on any processed row, optionally tied to one column | `message` = comment, `severity` (default `warning`) |

All three are resolved the same way (per row), except `meta_missing` (only by setting the page metadata). Differences:
- **Delete:** only `user` flags can be deleted (`DELETE`; anything else returns `409`).
- **Undo:** any resolved flag can be reopened (`POST /docs/{slug}/flags/reopen`).
- **Done docs:** adding a note to a `done` doc moves it back to `review`.
- **Reprocessing:** reprocessing a doc replaces all of its flags, notes included.

### API

All routes are under `/api`. OpenAPI is at `/docs` and `/openapi.json`. The WS event types are published via `GET /api/ws/schema`.

| Method | Path | Response |
|---|---|---|
| POST | `/batches` (multipart `name`, `files[]`, PDF only, `processing_mode` = `realtime`, optional `ringer`, `year`, `first_ring_no`) | `BatchOut` · 409 `DuplicateFiles` · 413 · 422 |
| GET | `/batches?page&size` | `Paginated[BatchOut]` |
| GET | `/batches/{slug}` · `/batches/{slug}/docs?page&size` | `BatchOut` · `Paginated[DocOut]` |
| PATCH | `/batches/{slug}` (body `BatchUpdate`) | `BatchOut` |
| DELETE | `/batches/{slug}` | 204 (soft delete) |
| GET | `/docs/{slug}` · `/docs/{slug}/flags?open=` | `DocDetail` · `list[FlagOut]` |
| PATCH | `/docs/{slug}` (body `DocUpdate`) | `DocOut` · 409 name taken or doc still processing · 422 invalid name |
| GET | `/docs/{slug}/file` | the uploaded PDF (`inline`) |
| GET | `/docs/{slug}/page/{num}/rows` | `PageRows` · 404 if the page is not processed · may backfill `raw` (see above) |
| POST | `/docs/{slug}/page/{num}/rows/{idx}/resolve` (body `RowUpdate`) | `ResolveOut` |
| POST | `/docs/{slug}/page/{num}/resolve` (body `PageUpdate`) | `ResolveOut` · 409 page has no ringer/year |
| PUT | `/docs/{slug}/page/{num}/meta` (body `PageMetaUpdate`) | `ResolveOut` (the resolved `meta_missing` flag) · 404 · 409 doc not processed · 422 |
| POST | `/docs/{slug}/flags` (body `FlagCreate`) | 201 `FlagChangeOut` · 404 unknown row · 409 doc not processed |
| DELETE | `/docs/{slug}/flags/{id}` | `FlagChangeOut` · 409 if not a `user` flag |
| POST | `/docs/{slug}/flags/reopen` (body `FlagIds`) | `FlagChangeOut` · 404 if an id is unknown |
| GET | `/docs/{slug}/artifacts/{raw\|cropped\|processed}/page/{num}` | JPEG / markdown |
| GET | `/review?batch=` / `?doc=` | `ReviewQueue` |
| GET | `/health` | `Health` |
| WS | `/ws` | `doc.status`, `batch.created`, `batch.updated`, `batch.deleted`, `review.pending` (also sent on connect) |

Every write that changes flags broadcasts `doc.status`, `batch.updated` and `review.pending`. Renames broadcast
`batch.updated` (and `doc.status` for docs); a delete broadcasts `batch.deleted` and `review.pending`.

### Schemas (`schemas.py`)

Enums (`enums.py`):

| Enum | Values |
|---|---|
| `DocStatus` | `queued`, `processing`, `review`, `done`, `error` |
| `ProcessingMode` | `realtime`, `batch` |
| `BatchJobStatus` | `validating`, `in_progress`, `finalizing`, `cancelling` (active), `completed`, `failed`, `expired`, `cancelled` |
| `ArtifactState` | `raw`, `cropped`, `processed` |
| `ColumnKey` | `ring_no`, `species`, `sex`, `age`, `date`, `time`, `wing_length_mm`, `weight_g`, `additional_remark` |
| `FlagSource` | `llm`, `rule`, `user` |
| `Severity` | `error`, `warning` |

Responses:

| Schema | Fields |
|---|---|
| `Paginated[T]` | `items: T[]`, `total`, `page` (1-based), `size` |
| `StatusCounts` | `queued`, `processing`, `review`, `done`, `error` (doc counts) |
| `BatchJobOut` | `status: BatchJobStatus`, `total_requests`, `completed_requests`, `failed_requests`, `error?`, `created_at`, `updated_at` |
| `BatchOut` | `slug`, `name`, `created_at`, `num_docs`, `counts: StatusCounts`, `open_flags`, `processing_mode`, `batch_jobs: BatchJobOut[]` (oldest first) |
| `DocOut` | `slug`, `batch_slug`, `filename`, `status: DocStatus`, `num_pages?`, `open_flags`, `error?`, `total_cost?` (USD), `processing_mode`, `updated_at` |
| `PageInfo` | `num`, `open_flags`, `page_confidence?` |
| `DocDetail` | `DocOut` + `batch_name`, `pages: PageInfo[]`, `artifact_url` (template with `{state}`, `{num}`) |
| `RowOut` | `idx` (1-based), `y0`, `y1` (px in the cropped image), `values: {ColumnKey: str}` (effective), `corrected: ColumnKey[]` |
| `PageRows` | `num`, `width`, `height` (cropped image), `columns: ColumnKey[]`, `column_x: {ColumnKey: [x0, x1]}`, `rows: RowOut[]`, `raw: RawFrame?`, `meta: PageMeta` |
| `PageMeta` | `ringer?`, `year?`, `first_ring_no?` |
| `RawFrame` | `width`, `height` (original image), `transform: [a, b, c, d, e, f]` (cropped → original pixels, SVG matrix) |
| `FlagOut` | `id`, `page`, `row`, `column?`, `source`, `severity`, `code?`, `params: {str: str\|float}`, `message`, `suggestion?`, `confidence?`, `resolved` |
| `ResolveOut` | `doc: DocOut`, `resolved_flag_ids: int[]` |
| `FlagChangeOut` | `doc: DocOut`, `flags: FlagOut[]` (created / reopened; empty on delete) |
| `DuplicateFiles` (409) | `detail: "duplicate_files"`, `filenames: str[]` |
| `ReviewItem` | `slug`, `batch_slug`, `batch_name`, `filename`, `open_flags` |
| `ReviewQueue` | `scope: all\|batch\|doc`, `files_left`, `flags_left`, `docs: ReviewItem[]` (oldest batch first, then filename) |
| `Health` | `status: "ok"` |

Requests:

| Schema | Fields |
|---|---|
| upload (multipart) | `name: str`, `files: File[]` (PDF), `processing_mode: ProcessingMode` (default `realtime`; unknown values 422), `ringer?` (≤ 120 chars, blank = none), `year?` (1900–current year), `first_ring_no?` (≤ 40 chars, blank = none) |
| `PageMetaUpdate` | `ringer` (1–120 chars, trimmed), `year` (1900–current year), `first_ring_no?` (≤ 40 chars, blank = none) |
| `RowUpdate` | `values: {ColumnKey: str}`, changed cells only; `{}` = accept the machine values |
| `FlagCreate` | `page`, `row`, `column?` (null = whole row), `message` (1–2000 chars), `severity` = `warning` |
| `FlagIds` | `ids: int[]` (at least 1) |
| `BatchUpdate` | `name` (1–120 chars) |
| `DocUpdate` | `filename` (1–255 chars; path parts are stripped, `.pdf` appended if missing) |

WebSocket events (server → client, discriminated by `type`; JSON schema at `GET /api/ws/schema`):

| `type` | Payload |
|---|---|
| `doc.status` | `doc: DocOut`, `progress?: {step: ArtifactState, page, pages}` (only while `processing`) |
| `batch.created` / `batch.updated` / `batch.deleted` | `batch: BatchOut` |
| `review.pending` | `files_left`, `flags_left` (global) |

### Database (`models.py`)

SQLite (WAL) at `WEB_DB_PATH`. The schema is managed with **Alembic** (`backend/api/migrations/`).
`init_db()` runs `upgrade head` on every start, also in Docker; there is no `alembic.ini` to ship.

- `0001` (baseline) creates the tables of a fresh DB. It also adopts a DB from before Alembic: existing tables
  stay, and the columns and indexes added later (`batch.deleted_at`, `doc.total_cost` with the backfill from
  `cost_per_page`, `page.estimated_cost`) are created if missing.
- `0002` adds `batch.processing_mode` (existing batches: `realtime`) and `openai_batch_jobs`.
- `0003` adds `page.raw_transform`, `raw_width`, `raw_height` (existing pages: `NULL`, filled in on first read).
- `0004` adds `batch.ringer`, `year` (upload defaults) and `page.ringer`, `year`, `first_ring_no`. Every page of a doc in `review`
  gets a `meta_missing` flag; `done` docs stay as they are.
- `0005` adds `batch.first_ring_no` (upload default for the first ring number).
- **Changing the schema:** edit `models.py`, then generate a revision and review it (SQLite: `batch_alter_table`):
  ```bash
  uv run alembic -c backend/api/migrations/alembic.ini revision --autogenerate -m "add x"
  uv run alembic -c backend/api/migrations/alembic.ini check     # no drift left
  ```
  `tests/api/test_db.py` fails if the models and the migrations differ.
- The CLI uses `WEB_DB_PATH`. Stop the container before migrating `data/docker/state/app.db` by hand.

Paths are stored relative to the artifact root.

| Table | Columns |
|---|---|
| `Batch` | `id`, `slug` (unique), `name`, `owner?`, `created_at`, `deleted_at?` (soft delete), `processing_mode`, `ringer?`, `year?`, `first_ring_no?` (upload defaults for the page metadata) |
| `Doc` | `id`, `slug` (unique), `batch_id`, `filename` (unique per batch), `status`, `num_pages?`, `open_flags` (denormalised), `error?`, `total_cost?`, `created_at`, `updated_at` |
| `Page` | `id`, `doc_id`, `num` (unique per doc), `width`, `height`, `col_bounds: int[]` (JSON), `page_confidence?`, `estimated_cost?`, `raw_transform?: float[6]` (JSON), `raw_width?`, `raw_height?`, `ringer?`, `year?`, `first_ring_no?` |
| `Row` | `id`, `page_id`, `idx` (unique per page), `y0`, `y1`, `values` (JSON, machine), `corrections` (JSON, human) |
| `Flag` | `id`, `doc_id`, `page_num`, `row_idx`, `column?`, `source`, `severity`, `code?`, `params` (JSON), `message`, `suggestion?`, `confidence?`, `resolved` |
| `openai_batch_jobs` | `openai_batch_id` (PK), `batch_id`, `input_file_id`, `output_file_id?`, `error_file_id?`, `status`, `total_requests`, `completed_requests`, `failed_requests`, `custom_ids` (JSON, the pages in this job), `page_errors` (JSON, `custom_id` → reason), `error?`, `collected_at?` (results persisted), `created_at`, `updated_at` |

`Page`, `Row` and `Flag` cascade on delete with their doc.

## Configuration

| Env | Default | Docker |
|---|---|---|
| `WEB_DATA_DIR` | `./data` | `/data` (compose: `./data/docker`) |
| `WEB_DB_PATH` | `<data>/state/app.db` | |
| `WEB_FRONTEND_DIR` | `frontend/dist/browser` | `/app/static` |
| `WEB_CPU_CONCURRENCY` | CPU count (1–256) | |
| `WEB_LLM_CONCURRENCY` | `16` (1–1024) | |
| `WEB_MAX_UPLOAD_MB` | `200` (per file) | |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL_NAME`, `LLM_REASONING_EFFORT`, `LLM_SEED`, `LLM_PROMPT_FILE`, `LLM_MAX_COMPLETION_TOKENS` (10,000), `STEP_CONCURRENCY` (CLI only; the API uses `WEB_LLM_CONCURRENCY`) | `.env` (see `.env.example`) | env |
| `LLM_PROMPT_FILE` | `data/prompts/llm_prompt.txt` | `/app/prompts/llm_prompt.txt` |
| `OCR_*` (incl. `OCR_SERVER_URL`), `LLAMA_CPP_*`, `MODEL_CACHE_DIR`, `HF_TOKEN` | `OcrSettings` / `LlamaCppSettings` in `backend/pipeline/settings.py` | not used (no OCR in the image) |
| `LLM_BATCH_MAX_BYTES` | `157286400` (150 MB; 1 KB–200 MB) per JSONL chunk | |
| `LLM_BATCH_MAX_REQUESTS` | `50000` (1–50,000) per chunk | |
| `LLM_BATCH_POLL_INTERVAL_SECONDS` | `30` | |
| `LLM_BATCH_BASE_URL`, `LLM_BATCH_API_KEY`, `LLM_BATCH_MODEL_NAME`, `LLM_BATCH_REASONING_EFFORT`, `LLM_BATCH_SEED`, `LLM_BATCH_PROMPT_FILE`, `LLM_BATCH_MAX_COMPLETION_TOKENS` | unset = the `LLM_*` value; another host needs its own key | env |
| `LOG_LEVEL` | `INFO` (any case) | |
| `LOG_FILE` | `<data>/logs/docdig.log`; empty = no file log | `/data/logs/docdig.log` (compose: `./data/docker/logs`) |
| `LOG_MAX_BYTES`, `LOG_BACKUP_COUNT` | `10485760` (10 MiB), `5` | |
| `LOG_FILE_FORMAT` | `json` (or `text`) | |
| `LOG_LIBS_LEVEL` | `WARNING` (httpx, openai, sqlalchemy, PIL, ...) | |

## Logging

`backend/logging_config.py` sets up logging for the API and the pipeline CLI (`setup_logging()`).

- The console gets plain text on stderr. The file gets one JSON object per line.
- The file is `<data>/logs/docdig.log` (`WEB_DATA_DIR`, else `./data`). In Docker that is `./data/docker/logs/`.
- It rotates at `LOG_MAX_BYTES`. Old files are `docdig.log.1` (newest) up to `docdig.log.<LOG_BACKUP_COUNT>`.
- JSON fields: `ts` (UTC), `level`, `logger`, `msg`, `process`, `module`, `line`, `exc` (traceback) and
  every `extra=` field.
- Each `/api` request gets one line from `backend.api.access` (`method`, `path`, `status`, `duration_ms`).
  `/api/health` is skipped; page image and PDF downloads log at `DEBUG`.
- Use `log = logging.getLogger(__name__)`. Add context with `extra=`, for example
  `log.info("page done", extra={"batch": batch_slug, "doc": doc_slug, "page": n})`.
  Do not use the standard record names (`name`, `module`, `msg`, ...) as `extra` keys.
- The pipeline CLI uses the same default file. Rotation is not safe across processes, so if the CLI runs
  next to the API, give it its own file (`LOG_FILE=data/logs/cli.log`) or none (`LOG_FILE=`).
- Read the file with `jq`, e.g. `jq -c 'select(.doc == "my-doc")' data/logs/docdig.log`.

## Tests

`uv run pytest` runs everything in `tests/` in about 20 s, without network or LLM calls.

| Folder | What it covers |
|---|---|
| `tests/api/` | every route, flag rules, processing (`_persist`, `_fail`, semaphores, threads vs. loop, cancel, re-queue), Batch API mode (`test_batch_jobs.py`), WebSocket events, Alembic migrations (fresh, pre-Alembic, drift, downgrade). Each test gets its own SQLite file and artifact folder (`api` fixture); the processor never starts. |
| `tests/pipeline/` | image extraction, table extraction and orientation on synthetic forms and the sample scans, `Pipeline`/`collect_result`, the LLM step with a fake client, request builder / response parser, `batch_api` (ids, chunking, output, driver), the CLI |
| `tests/benchmark/` | the scoring rules, collecting raw cells and building the report (`benchmark/`) |
| `tests/test_logging.py` | JSON format, rotation, settings |

- `tests/conftest.py` sets a dummy `LLM_BASE_URL`/`LLM_API_KEY`, `LOG_FILE=` and a temporary
  `WEB_DATA_DIR` before anything is imported, so tests never touch `data/`.
- Tests that render PDFs need `pdftoppm` (poppler) and are skipped without it.
- `tests/fake_openai.py` is a fake OpenAI `/v1/files` + `/v1/batches` server on `httpx2.MockTransport`. The real
  `AsyncOpenAI` client talks to it, so the Batch API tests never touch the network.
- `tests/conftest.py` sets `DOCDIG_ENV_FILE=` (empty): no settings class reads the project `.env` in tests, so
  real (`LLM_BATCH_*`) credentials there can never cause a paid call. Outside tests `DOCDIG_ENV_FILE` can point
  to another file.
- Coverage: `uv run pytest --cov=backend`. Keep `concurrency = ["greenlet", "thread"]` in
  `[tool.coverage.run]`, otherwise code after async SQLAlchemy calls shows as uncovered.
- The GitLab `test:backend` job runs ruff and pytest with coverage; `test:frontend` runs Biome and `ng test`.

## Later: auth + Nextcloud

- `auth.current_user` is already a dependency of every batch, doc and review route. A Nextcloud login (username + app password checked via OCS, then an HttpOnly session cookie) only needs to replace it. `Batch.owner` is stored.
- `ArtifactStore.after_upload / after_processing / after_review` are the sync hook points. The artifact tree `batches/<batch>/<doc>/` is self-contained and can be mirrored 1:1. The DB in `state/` stays local.
