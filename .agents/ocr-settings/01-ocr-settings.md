# 01-ocr-settings: Split OCR settings out of the pipeline Settings

**TL;DR:** The flat `ocr_*` / `llama_cpp_*` fields in `backend/pipeline/settings.py` are now `OcrSettings` (with a nested `LlamaCppSettings`), and `OcrExtractor` gets its config passed in, the same way `LlmExtractor` does.

## What changed
- `Settings.ocr_model`, `settings.llama_cpp_bin`, ... -> `settings.ocr.model`, `settings.ocr.llama_cpp.bin`, ...
- `OcrExtractor(config: OcrSettings | None = None)`, default `settings.ocr`; the step no longer reads the global settings.
- `OCR_SERVER_URL` and `HF_TOKEN` were read with `os.environ` inside the step; now they are settings fields (`server_url: HttpUrl`, `hf_token: SecretStr`, so the token no longer shows up in `repr`).
- OCR sizes (`ctx_size`, token limits) must be >= 1; a bad value fails at startup.
- Env var names are unchanged.

## Assumptions
| Assumed | Why | If wrong / how to check |
|---|---|---|
| `MODEL_CACHE_DIR` and `HF_TOKEN` keep their unprefixed names (`validation_alias`) | existing `.env` files keep working; `HF_TOKEN` is the standard Hugging Face name | drop the alias to make them `OCR_*` |
| `HF_TOKEN` only in the process env (not `.env`) is still used | `hf_hub_download(token=None)` reads it itself | — |
| Web `Settings` (`WEB_*`) and `LogSettings` stay as they are | already small, single-purpose classes | — |
| `step_concurrency` stays on `Settings` | shared by the CLI pipeline, not one step's config | — |

## Files & tests
- `backend/pipeline/settings.py` - `LlamaCppSettings`, `OcrSettings`, `Settings.ocr`
- `backend/pipeline/steps/ocr_extractor.py` - uses `self.config`
- `docs/backend.md`, `.env.example` - mention the classes and `OCR_SERVER_URL`
- Tests (`tests/pipeline/test_settings.py`): env names kept, defaults need no files, invalid `OCR_CTX_SIZE` rejected, `OcrExtractor` default/custom config
