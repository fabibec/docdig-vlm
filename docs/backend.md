# Backend

## Pipeline (`backend/pipeline`)

Standalone, no web dependencies. `build_pipeline()` in `__init__.py` assembles the default steps:

| Step | Class | Reads | Writes |
|---|---|---|---|
| `raw` | `ImgExtractor` | input PDF | `raw/pNNN.jpg` |
| `cropped` | `TableExtractor` | `raw/` | `cropped/pNNN.jpg`, `cropped/pNNN.geom.json`, `cropped/outlines/`, optional `cropped/grid/` |
| `cropped` | `TableOrientationDetector` | `raw/`, `cropped/pNNN.geom.json` | rotates `raw/pNNN.jpg` upright and re-runs the table extraction (see below) |
| `processed` | `LlmExtractor` | `cropped/` | `processed/pNNN.json` (`ExtractionResult`, incl. `estimated_cost`), `processed/pNNN.md`, `processed/pNNN.csv` |
| `processed` | `LlmPostprocessor` | `processed/pNNN.json` | rewrites the three `processed/` files with ditto marks resolved (see below) |
| `ocr` (optional) | `OcrExtractor` | `cropped/` | `ocr/pNNN.md`. Ovis OCR via a local `llama-server` (`lib/`, models in `models/`). |
| `tesseract` (optional) | `TesseractExtractor` | `cropped/` | `tesseract/pNNN.md`. Experimental cell-by-cell OCR for the newer 74-box form. |

- `PipelineTask` describes one PDF: output folder, optional page filter and `on_progress(step, page, pages)` callback.
- `Pipeline.run(task, only=[...])` returns a `DocResult`: per page, the geometry, the LLM `PageTable` and the
  estimated LLM cost (`genai-prices`).
- `LlmExtractor` is an `AsyncPipelineStep`: `execute(task)` for sync callers (CLI, benchmark),
  `await aexecute(task, limiter)` inside an event loop (the web app passes its shared LLM semaphore).
- `build_pipeline(ocr=…, tesseract=…)`: the OCR steps need the `ocr` dependency group and are imported lazily.
  When one of them is enabled, the LLM step is left out.
- The LLM is called through the OpenAI client against any compatible endpoint (`LLM_BASE_URL`, e.g. OpenRouter).
  The prompt is `data/prompts/llm_prompt.txt`.

**Orientation** (`TableOrientationDetector`, registered under the step name `cropped`, so `--steps cropped`
includes it):
- Sideways (90°/270°): more columns than rows and a landscape crop. The position of the tallest "row" (the wide
  species column) decides the direction.
- Upside-down (180°): portrait crop with the wide column on the right, or the header in the lower half.
- The corrected `raw/pNNN.jpg` is written back and the crop + geometry are regenerated, so later steps only
  ever see upright pages.

**Post-processing** (`LlmPostprocessor`, step name `processed`, runs right after the LLM):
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

Lines closer than 0.75 × the median row height are dropped (`drop_spurious_lines`). This catches crossed-out rows and underlined handwriting.

## Web app (`backend/api`)

| Module | Purpose |
|---|---|
| `app.py` | FastAPI app, lifespan (DB + processor), `/api` router, access log, SPA fallback |
| `config.py` | `Settings` (env prefix `WEB_`) |
| `db.py`, `models.py` | async SQLite (WAL) + SQLModel tables `Batch`, `Doc`, `Page`, `Row`, `Flag` |
| `schemas.py`, `enums.py` | every request/response + WS event model |
| `processing.py` | runs the pipeline in-process (bounded asyncio), persistence, events |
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
- After a job, the main process replaces the doc's pages, rows and flags. The status becomes `review` (open flags), `done`, or `error`.
- Each page stores its `estimated_cost`; `Doc.total_cost` is the sum over the pages.
- On startup, docs left in `processing` are re-queued.

### Data rules

- `Row.values` holds the machine output and is never changed. Human edits go to `Row.corrections`. The API always returns the merged values.
- Resolving is per row: `POST /api/docs/{slug}/page/{num}/rows/{idx}/resolve` stores the changed cells and resolves every open flag of that row. A value equal to the machine value removes the correction, so sending a row's previous values restores it exactly (that is how undo works).
- `Doc.open_flags` and `Doc.status` (`review` ⇄ `done`) are recomputed by `queries.refresh_doc_flags` after every flag change.
- `processed` artifacts are rendered from the DB, so the markdown includes corrections.
- **Batch deletion is soft:** `DELETE /batches/{slug}` sets `Batch.deleted_at`. Deleted batches disappear from every listing, the review queue and the doc routes (404), but their files stay on disk and the DB rows remain.
- **Renaming:** a batch rename only changes `Batch.name` (the slug stays). A doc rename changes `Doc.filename` and renames the input PDF on disk; `.pdf` is appended if missing and the name must be unique within the batch (409). Docs that are `queued` or `processing` can't be renamed (409), because the worker reads the input file.
- `PageRows.column_x` maps each column key to its x-range in the cropped image (`additional_remark` spans the last 3 printed columns). See `COLUMN_GRID_SPAN` in `enums.py`.

### Flags

| Source | Created from | Fields |
|---|---|---|
| `llm` | every `Uncertainty` with a row number. The printed header (e.g. "Espèce") is mapped to a column key in `flags.HEADER_KEYS`. | `message` = reason, `suggestion` = best guess, `confidence`, `params.value` = value read |
| `rule` | non-empty cells: `not_a_number`, `weight_out_of_range` (2–2000 g), `wing_out_of_range` (20–700 mm), `time_format` (H:MM) | `code` + `params` for the frontend translations, English `message` fallback |
| `user` | a reviewer note via `POST /docs/{slug}/flags`, on any processed row, optionally tied to one column | `message` = comment, `severity` (default `warning`) |

All three are resolved the same way (per row). Differences:
- **Delete:** only `user` flags can be deleted (`DELETE`; anything else returns `409`).
- **Undo:** any resolved flag can be reopened (`POST /docs/{slug}/flags/reopen`).
- **Done docs:** adding a note to a `done` doc moves it back to `review`.
- **Reprocessing:** reprocessing a doc replaces all of its flags, notes included.

### API

All routes are under `/api`. OpenAPI is at `/docs` and `/openapi.json`. The WS event types are published via `GET /api/ws/schema`.

| Method | Path | Response |
|---|---|---|
| POST | `/batches` (multipart `name`, `files[]`, PDF only) | `BatchOut` · 409 `DuplicateFiles` · 413 · 422 |
| GET | `/batches?page&size` | `Paginated[BatchOut]` |
| GET | `/batches/{slug}` · `/batches/{slug}/docs?page&size` | `BatchOut` · `Paginated[DocOut]` |
| PATCH | `/batches/{slug}` (body `BatchUpdate`) | `BatchOut` |
| DELETE | `/batches/{slug}` | 204 (soft delete) |
| GET | `/docs/{slug}` · `/docs/{slug}/flags?open=` | `DocDetail` · `list[FlagOut]` |
| PATCH | `/docs/{slug}` (body `DocUpdate`) | `DocOut` · 409 name taken or doc still processing · 422 invalid name |
| GET | `/docs/{slug}/file` | the uploaded PDF (`inline`) |
| GET | `/docs/{slug}/page/{num}/rows` | `PageRows` · 404 if the page is not processed |
| POST | `/docs/{slug}/page/{num}/rows/{idx}/resolve` (body `RowUpdate`) | `ResolveOut` |
| POST | `/docs/{slug}/page/{num}/resolve` (body `PageUpdate`) | `ResolveOut` |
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
| `ArtifactState` | `raw`, `cropped`, `processed` |
| `ColumnKey` | `ring_no`, `species`, `sex`, `age`, `date`, `time`, `wing_length_mm`, `weight_g`, `additional_remark` |
| `FlagSource` | `llm`, `rule`, `user` |
| `Severity` | `error`, `warning` |

Responses:

| Schema | Fields |
|---|---|
| `Paginated[T]` | `items: T[]`, `total`, `page` (1-based), `size` |
| `StatusCounts` | `queued`, `processing`, `review`, `done`, `error` (doc counts) |
| `BatchOut` | `slug`, `name`, `created_at`, `num_docs`, `counts: StatusCounts`, `open_flags` |
| `DocOut` | `slug`, `batch_slug`, `filename`, `status: DocStatus`, `num_pages?`, `open_flags`, `error?`, `total_cost?` (USD), `updated_at` |
| `PageInfo` | `num`, `open_flags`, `page_confidence?` |
| `DocDetail` | `DocOut` + `batch_name`, `pages: PageInfo[]`, `artifact_url` (template with `{state}`, `{num}`) |
| `RowOut` | `idx` (1-based), `y0`, `y1` (px in the cropped image), `values: {ColumnKey: str}` (effective), `corrected: ColumnKey[]` |
| `PageRows` | `num`, `width`, `height` (cropped image), `columns: ColumnKey[]`, `column_x: {ColumnKey: [x0, x1]}`, `rows: RowOut[]` |
| `FlagOut` | `id`, `page`, `row`, `column?`, `source`, `severity`, `code?`, `params: {str: str\|float}`, `message`, `suggestion?`, `confidence?`, `resolved` |
| `ResolveOut` | `doc: DocOut`, `resolved_flag_ids: int[]` |
| `FlagChangeOut` | `doc: DocOut`, `flags: FlagOut[]` (created / reopened; empty on delete) |
| `DuplicateFiles` (409) | `detail: "duplicate_files"`, `filenames: str[]` |
| `ReviewItem` | `slug`, `batch_slug`, `filename`, `open_flags` |
| `ReviewQueue` | `scope: all\|batch\|doc`, `files_left`, `flags_left`, `docs: ReviewItem[]` (oldest batch first, then filename) |
| `Health` | `status: "ok"` |

Requests:

| Schema | Fields |
|---|---|
| upload (multipart) | `name: str`, `files: File[]` (PDF) |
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

SQLite (WAL) at `WEB_DB_PATH`. Tables are created with `create_all`. New columns on existing DBs are added by
the small `ALTER TABLE` migration in `db._migrate_columns` (run by `init_db()` on startup), so extend it whenever
you add a column. Paths are stored relative to the artifact root.

| Table | Columns |
|---|---|
| `Batch` | `id`, `slug` (unique), `name`, `owner?`, `created_at`, `deleted_at?` (soft delete) |
| `Doc` | `id`, `slug` (unique), `batch_id`, `filename` (unique per batch), `status`, `num_pages?`, `open_flags` (denormalised), `error?`, `total_cost?`, `created_at`, `updated_at` |
| `Page` | `id`, `doc_id`, `num` (unique per doc), `width`, `height`, `col_bounds: int[]` (JSON), `page_confidence?`, `estimated_cost?` |
| `Row` | `id`, `page_id`, `idx` (unique per page), `y0`, `y1`, `values` (JSON, machine), `corrections` (JSON, human) |
| `Flag` | `id`, `doc_id`, `page_num`, `row_idx`, `column?`, `source`, `severity`, `code?`, `params` (JSON), `message`, `suggestion?`, `confidence?`, `resolved` |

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
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL_NAME`, `LLM_REASONING_EFFORT`, `LLM_SEED`, `LLM_PROMPT_FILE`, `STEP_CONCURRENCY` (CLI only; the API uses `WEB_LLM_CONCURRENCY`) | `.env` (see `.env.example`) | env |
| `LLM_PROMPT_FILE` | `data/prompts/llm_prompt.txt` | `/app/prompts/llm_prompt.txt` |
| `OCR_*`, `LLAMA_CPP_*`, `MODEL_CACHE_DIR`, `HF_TOKEN` | see `backend/pipeline/settings.py` | not used (no OCR in the image) |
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
| `tests/api/` | every route, flag rules, processing (`_persist`, `_fail`, semaphores, threads vs. loop, cancel, re-queue), WebSocket events, DB migration. Each test gets its own SQLite file and artifact folder (`api` fixture); the processor never starts. |
| `tests/pipeline/` | image extraction, table extraction and orientation on synthetic forms and the sample scans, `Pipeline`/`collect_result`, the LLM step with a fake client, the CLI |
| `tests/benchmark/` | the scoring rules, collecting raw cells and building the report (`benchmark/`) |
| `tests/test_logging.py` | JSON format, rotation, settings |

- `tests/conftest.py` sets a dummy `LLM_BASE_URL`/`LLM_API_KEY`, `LOG_FILE=` and a temporary
  `WEB_DATA_DIR` before anything is imported, so tests never touch `data/`.
- Tests that render PDFs need `pdftoppm` (poppler) and are skipped without it.
- Coverage: `uv run pytest --cov=backend`. Keep `concurrency = ["greenlet", "thread"]` in
  `[tool.coverage.run]`, otherwise code after async SQLAlchemy calls shows as uncovered.
- The GitLab `test:backend` job runs ruff and pytest with coverage; `test:frontend` runs Biome and `ng test`.

## Later: auth + Nextcloud

- `auth.current_user` is already a dependency of every batch, doc and review route. A Nextcloud login (username + app password checked via OCS, then an HttpOnly session cookie) only needs to replace it. `Batch.owner` is stored.
- `ArtifactStore.after_upload / after_processing / after_review` are the sync hook points. The artifact tree `batches/<batch>/<doc>/` is self-contained and can be mirrored 1:1. The DB in `state/` stays local.
