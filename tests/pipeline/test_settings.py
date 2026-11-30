"""backend/pipeline/settings.py: LLM_* (realtime) and LLM_BATCH_* (batch, field-wise fallback to LLM_*)."""

import pytest
from pydantic import ValidationError

from backend.pipeline import settings as settings_mod
from backend.pipeline.directories import ENV_FILE
from backend.pipeline.settings import LlmBatchSettings, LlmSettings, Settings
from backend.pipeline.steps import LlmExtractor

BASE = {"LLM_BASE_URL": "https://openrouter.ai/api/v1", "LLM_API_KEY": "sk-or-realtime"}


@pytest.fixture
def env(monkeypatch):
    for var in list(__import__("os").environ):
        if var.startswith("LLM_"):
            monkeypatch.delenv(var)

    def set_env(**values: str):
        for k, v in (BASE | values).items():
            monkeypatch.setenv(k, v)

    return set_env


def test_tests_never_read_the_dev_env_file():
    assert ENV_FILE is None  # tests/conftest.py sets DOCDIG_ENV_FILE=""


def test_without_batch_settings_batch_uses_the_realtime_ones(env):
    env()
    s = Settings()
    assert not s.has_batch_overrides
    assert s.llm_batch == s.llm
    assert str(s.llm.base_url) == "https://openrouter.ai/api/v1"
    assert (s.llm.provider_id, s.llm.model_ref) == ("openai", "gpt-6-luna")


def test_batch_settings_override_field_by_field(env):
    env(
        LLM_BATCH_BASE_URL="https://api.openai.com/v1",
        LLM_BATCH_API_KEY="sk-openai-batch",
        LLM_BATCH_MODEL_NAME="openai/gpt-6-luna-mini",
        LLM_BATCH_SEED="7",
        LLM_REASONING_EFFORT="medium",
    )
    s = Settings()
    assert s.has_batch_overrides
    b = s.llm_batch
    assert str(b.base_url) == "https://api.openai.com/v1"
    assert b.api_key.get_secret_value() == "sk-openai-batch"
    assert (b.model_name, b.seed) == ("openai/gpt-6-luna-mini", 7)
    assert b.reasoning_effort == "medium"  # not overridden -> LLM_REASONING_EFFORT
    assert b.prompt_file == s.llm.prompt_file
    assert s.llm.api_key.get_secret_value() == "sk-or-realtime"  # realtime untouched


def test_only_a_batch_model_keeps_endpoint_and_key(env):
    env(LLM_BATCH_MODEL_NAME="openai/gpt-6-luna-mini")
    b = Settings().llm_batch
    assert str(b.base_url) == BASE["LLM_BASE_URL"]
    assert b.api_key.get_secret_value() == "sk-or-realtime"


def test_empty_batch_values_count_as_unset(env):
    env(LLM_BATCH_MODEL_NAME="", LLM_BATCH_BASE_URL="")
    assert not Settings().has_batch_overrides


def test_realtime_key_is_never_sent_to_another_batch_host(env):
    env(LLM_BATCH_BASE_URL="https://api.openai.com/v1")
    with pytest.raises(ValidationError, match="LLM_BATCH_API_KEY"):
        Settings()


def test_same_host_other_path_may_reuse_the_key(env):
    env(LLM_BATCH_BASE_URL="https://openrouter.ai/api/v1/")
    assert Settings().llm_batch.api_key.get_secret_value() == "sk-or-realtime"


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("LLM_BATCH_BASE_URL", "not a url"),
        ("LLM_BATCH_REASONING_EFFORT", "extreme"),
        ("LLM_BATCH_SEED", "abc"),
        ("LLM_BATCH_MODEL_NAME", "no-provider"),
        ("LLM_BATCH_MODEL_NAME", "openai/gpt 6"),
        ("LLM_BATCH_PROMPT_FILE", "/does/not/exist.txt"),
        ("LLM_MODEL_NAME", "/gpt"),
        ("LLM_BASE_URL", "ftp://x"),
    ],
)
def test_invalid_values_fail_at_startup(env, var, value):
    env(**{var: value})
    with pytest.raises(ValidationError):
        Settings()


def test_missing_realtime_credentials_fail(env, monkeypatch):
    env()
    monkeypatch.delenv("LLM_API_KEY")
    with pytest.raises(ValidationError, match="api_key"):
        LlmSettings()


def test_api_keys_are_secret_in_repr_and_dumps(env):
    env(LLM_BATCH_API_KEY="sk-batch-secret", LLM_BATCH_BASE_URL="https://api.openai.com/v1")
    s = Settings()
    for text in (repr(s), repr(s.llm_batch), s.llm.model_dump_json(), str(LlmBatchSettings())):
        assert "sk-or-realtime" not in text and "sk-batch-secret" not in text


def test_extractor_uses_only_the_settings_it_is_given(env):
    env(LLM_BATCH_BASE_URL="https://api.openai.com/v1", LLM_BATCH_API_KEY="k2", LLM_BATCH_MODEL_NAME="a/b")
    s = Settings()
    rt, batch = LlmExtractor(s.llm), LlmExtractor(s.llm_batch)
    for ext in (rt, batch):
        ext.setup()
    try:
        assert str(rt.client.base_url).startswith("https://openrouter.ai") and rt.model == "openai/gpt-6-luna"
        assert str(batch.client.base_url).startswith("https://api.openai.com") and batch.model == "a/b"
        assert batch.client.api_key == "k2" and (batch.provider_id, batch.model_ref) == ("a", "b")
    finally:
        rt.close()
        batch.close()


def test_default_extractor_uses_the_module_settings():
    assert LlmExtractor().config == settings_mod.settings.llm


def test_batch_limits_live_under_llm_batch(env, monkeypatch):
    env(LLM_BATCH_MAX_BYTES="2048", LLM_BATCH_MAX_REQUESTS="10", LLM_BATCH_POLL_INTERVAL_SECONDS="5")
    monkeypatch.setenv("BATCH_MAX_BYTES", "4096")  # old name: ignored
    s = Settings()
    assert (s.batch.max_bytes, s.batch.max_requests, s.batch.poll_interval_seconds) == (2048, 10, 5.0)
    assert not s.has_batch_overrides  # batch-only limits are not LLM overrides
    assert s.llm_batch == s.llm


def test_batch_limit_defaults(env):
    env()
    b = Settings().batch
    assert (b.max_bytes, b.max_requests, b.poll_interval_seconds) == (150 * 1024 * 1024, 50_000, 30.0)


@pytest.mark.parametrize(
    ("var", "value"),
    [
        ("LLM_BATCH_MAX_BYTES", "100"),
        ("LLM_BATCH_MAX_BYTES", str(300 * 1024 * 1024)),
        ("LLM_BATCH_MAX_REQUESTS", "0"),
        ("LLM_BATCH_MAX_REQUESTS", "50001"),
        ("LLM_BATCH_POLL_INTERVAL_SECONDS", "0"),
        ("LLM_MAX_COMPLETION_TOKENS", "0"),
        ("LLM_MAX_COMPLETION_TOKENS", "lots"),
        ("LLM_BATCH_MAX_COMPLETION_TOKENS", "-5"),
    ],
)
def test_invalid_limits_fail_at_startup(env, var, value):
    env(**{var: value})
    with pytest.raises(ValidationError):
        Settings()


def test_max_completion_tokens_default_and_batch_override(env):
    env()
    assert Settings().llm.max_completion_tokens == 10_000
    env(LLM_MAX_COMPLETION_TOKENS="8000", LLM_BATCH_MAX_COMPLETION_TOKENS="12000")
    s = Settings()
    assert (s.llm.max_completion_tokens, s.llm_batch.max_completion_tokens) == (8000, 12000)
    assert s.has_batch_overrides


def test_extractor_sends_max_completion_tokens(env, tmp_path):
    env(LLM_MAX_COMPLETION_TOKENS="1234")
    ext = LlmExtractor(Settings().llm)
    ext.setup()
    try:
        image = tmp_path / "p001.jpg"
        image.write_bytes(b"\xff\xd8")
        assert ext.request_body(image)["max_completion_tokens"] == 1234
    finally:
        ext.close()


@pytest.fixture
def ocr_env(monkeypatch, env):
    env()
    for var in list(__import__("os").environ):
        if var.startswith(("OCR_", "LLAMA_CPP_")) or var in ("MODEL_CACHE_DIR", "HF_TOKEN"):
            monkeypatch.delenv(var)
    return monkeypatch


def test_ocr_settings_keep_their_env_var_names(ocr_env, tmp_path):
    for k, v in {
        "OCR_MODEL": "org/repo",
        "OCR_CTX_SIZE": "4096",
        "OCR_SERVER_URL": "http://ocr.local:8080",
        "MODEL_CACHE_DIR": str(tmp_path / "models"),
        "HF_TOKEN": "hf-secret",
        "LLAMA_CPP_BIN": str(tmp_path / "llama-server"),
    }.items():
        ocr_env.setenv(k, v)
    ocr = Settings().ocr
    assert (ocr.model, ocr.ctx_size, str(ocr.server_url)) == ("org/repo", 4096, "http://ocr.local:8080/")
    assert ocr.model_cache_dir == tmp_path / "models"
    assert ocr.hf_token is not None and ocr.hf_token.get_secret_value() == "hf-secret"
    assert "hf-secret" not in repr(ocr)
    assert ocr.llama_cpp.bin == tmp_path / "llama-server"


def test_ocr_settings_defaults_need_no_files(ocr_env):
    ocr = Settings().ocr
    assert ocr.server_url is None and ocr.hf_token is None
    assert ocr.llama_cpp.bin.name == "llama-server"


def test_ocr_settings_reject_bad_values(ocr_env):
    ocr_env.setenv("OCR_CTX_SIZE", "0")
    with pytest.raises(ValidationError, match="ctx_size"):
        Settings()


def test_ocr_extractor_defaults_to_the_global_ocr_settings(ocr_env):
    pytest.importorskip("huggingface_hub")
    from backend.pipeline.steps import OcrExtractor

    assert OcrExtractor().config == settings_mod.settings.ocr
    custom = Settings().ocr.model_copy(update={"model": "org/other"})
    assert OcrExtractor(custom).config is custom
