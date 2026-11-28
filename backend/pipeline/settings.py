"""Pipeline settings from env vars / the project ``.env`` (``directories.ENV_FILE``).

LLM settings come in pairs: ``LLM_*`` for realtime calls, ``LLM_BATCH_*`` for the Batch API. Every ``LLM_BATCH_*``
that is set replaces its ``LLM_*`` counterpart for batch requests; everything unset falls back to ``LLM_*``.
The Batch API's own limits (``LLM_BATCH_MAX_BYTES``, ``LLM_BATCH_MAX_REQUESTS``, ``LLM_BATCH_POLL_INTERVAL_SECONDS``)
have no realtime counterpart.
Steps get only the ``LlmSettings`` they need (``LlmExtractor(settings.llm)`` / ``LlmExtractor(settings.llm_batch)``).
"""

from pathlib import Path
from typing import Literal

from pydantic import Field, FilePath, HttpUrl, PrivateAttr, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from backend.pipeline.directories import ENV_FILE, PROJECT_ROOT, PROMPT_DIR

ReasoningEffort = Literal["none", "minimal", "low", "medium", "high", "xhigh", "max"]
MODEL_NAME_PATTERN = r"^[^/\s]+/\S+$"  # provider/model, also used to look up prices


class LlmSettings(BaseSettings):
    """One LLM endpoint + model (env prefix ``LLM_``): what ``LlmExtractor`` needs, nothing else."""

    model_config = SettingsConfigDict(env_prefix="LLM_", env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    base_url: HttpUrl
    api_key: SecretStr
    model_name: str = Field(default="openai/gpt-6-luna", pattern=MODEL_NAME_PATTERN)
    reasoning_effort: ReasoningEffort = "low"
    seed: int = 42
    prompt_file: FilePath = PROMPT_DIR / "llm_prompt.txt"
    # Output limit per page, reasoning tokens included; a page that hits it fails (finish_reason=length).
    max_completion_tokens: int = Field(default=10_000, ge=1, le=1_000_000)

    @property
    def provider_id(self) -> str:
        return self.model_name.split("/", 1)[0]

    @property
    def model_ref(self) -> str:
        return self.model_name.split("/", 1)[1]


class LlmBatchSettings(BaseSettings):
    """``LLM_BATCH_*``: the batch values that differ from ``LLM_*`` (unset or empty = use the realtime value), plus
    the Batch API's own limits."""

    model_config = SettingsConfigDict(
        env_prefix="LLM_BATCH_", env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore", env_ignore_empty=True
    )

    base_url: HttpUrl | None = None
    api_key: SecretStr | None = None
    model_name: str | None = Field(default=None, pattern=MODEL_NAME_PATTERN)
    reasoning_effort: ReasoningEffort | None = None
    seed: int | None = None
    prompt_file: FilePath | None = None
    max_completion_tokens: int | None = Field(default=None, ge=1, le=1_000_000)

    # Batch API only. OpenAI's limits per input file are 200 MB and 50,000 requests; a chunk is closed before
    # either of these is reached.
    max_bytes: int = Field(default=150 * 1024 * 1024, ge=1024, le=200 * 1024 * 1024)
    max_requests: int = Field(default=50_000, ge=1, le=50_000)
    poll_interval_seconds: float = Field(default=30.0, ge=0.01, le=3600)

    def values(self) -> dict:
        """The ``LlmSettings`` fields that are set here (the overrides)."""
        return {name: value for name, value in self if name in LlmSettings.model_fields and value is not None}

    def apply(self, base: LlmSettings) -> LlmSettings:
        """``base`` with the set fields replaced. Refuses to send the realtime key to another host."""
        values = self.values()
        if "base_url" in values and values["base_url"].host != base.base_url.host and "api_key" not in values:
            raise ValueError(
                f"LLM_BATCH_BASE_URL points to {values['base_url'].host}, not {base.base_url.host}: set "
                "LLM_BATCH_API_KEY as well (the LLM_API_KEY is never sent to another host)"
            )
        return base.model_copy(update=values)


class Settings(BaseSettings):
    llm: LlmSettings = Field(default_factory=lambda: LlmSettings())  # type: ignore[call-arg]  (from env)
    batch: LlmBatchSettings = Field(default_factory=LlmBatchSettings)  # LLM_BATCH_*
    step_concurrency: int = Field(default=100, ge=1)  # LLM requests per document (CLI; the API shares one limit)

    # OCR Extractor
    ocr_model: str = Field(default="Abiray/OvisOCR2-GGUF")
    ocr_llm_file: str = Field(default="OvisOCR2-F16.gguf")
    ocr_mmproj_file: str = Field(default="mmproj-F32.gguf")
    hf_token: str | None = None

    # Plain Path (not FilePath/DirectoryPath): OCR is optional, so these must not be required to
    # exist at import time (e.g. in the Docker image). They are checked/created when OCR starts.
    llama_cpp_dir: Path = Field(default=PROJECT_ROOT / "lib")
    llama_cpp_bin: Path = Field(default=PROJECT_ROOT / "lib" / "llama-server")
    llama_cpp_log_file: Path = Field(default=PROJECT_ROOT / "llama-server.log")
    model_cache_dir: Path = Field(default=PROJECT_ROOT / "models" / "ovis-ocr2")

    ocr_ctx_size: int = Field(default=16384)
    ocr_max_output_tokens: int = Field(default=8192)
    ocr_image_min_tokens: int = Field(default=256)
    ocr_image_max_tokens: int = Field(default=4096)

    model_config = SettingsConfigDict(env_file=ENV_FILE, env_file_encoding="utf-8", extra="ignore")

    _llm_batch: LlmSettings = PrivateAttr()

    @model_validator(mode="after")
    def _merge_batch(self):
        self._llm_batch = self.batch.apply(self.llm)  # fails at startup, not on the first batch
        return self

    @property
    def llm_batch(self) -> LlmSettings:
        """The settings for Batch API requests: ``LLM_BATCH_*`` where set, ``LLM_*`` otherwise."""
        return self._llm_batch

    @property
    def has_batch_overrides(self) -> bool:
        return bool(self.batch.values())


settings = Settings()
