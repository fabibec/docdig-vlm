"""The shared request builder / response parser (realtime and Batch API use the same functions)."""

import json

import pytest

from backend.pipeline.llm_request import (
    BATCH_DISCOUNT,
    LlmInvalidOutput,
    LlmRefusal,
    build_chat_request,
    dumps_line,
    estimate_cost,
    parse_chat_response,
)
from tests.pipeline.test_llm_extractor import completion_body, table


@pytest.fixture
def image(tmp_path):
    p = tmp_path / "p001.jpg"
    p.write_bytes(b"\xff\xd8abc")
    return p


def test_build_chat_request_is_json_serialisable_and_complete(image):
    body = build_chat_request(
        model="openai/gpt-4o", prompt="P", image=image, reasoning_effort="low", seed=7, max_completion_tokens=10_000
    )
    assert json.loads(json.dumps(body)) == body
    assert body["model"] == "openai/gpt-4o"
    assert body["messages"][0] == {"role": "system", "content": "P"}
    assert body["messages"][1]["content"][1]["image_url"]["url"] == "data:image/jpeg;base64,/9hhYmM="
    schema = body["response_format"]["json_schema"]
    assert schema["strict"] is True and "rows" in schema["schema"]["properties"]
    assert (body["reasoning_effort"], body["seed"], body["max_completion_tokens"]) == ("low", 7, 10_000)


def test_build_chat_request_leaves_out_unset_options(image):
    body = build_chat_request(model="a/b", prompt="P", image=image)
    assert not {"seed", "reasoning_effort", "max_completion_tokens"} & set(body)


def test_dumps_line_is_one_batch_api_jsonl_line():
    line = dumps_line("1:2:p003", {"model": "m"})
    assert line.endswith(b"\n") and line.count(b"\n") == 1
    assert json.loads(line) == {
        "custom_id": "1:2:p003",
        "method": "POST",
        "url": "/v1/chat/completions",
        "body": {"model": "m"},
    }


def test_parse_applies_the_batch_discount():
    body = completion_body(parsed=table(), prompt_tokens=1000, completion_tokens=400)
    full = parse_chat_response(body, model="openai/gpt-4o", label="p1")
    half = parse_chat_response(body, model="openai/gpt-4o", label="p1", batch_api=True)
    assert full.estimated_cost == estimate_cost("openai", "gpt-4o", 1000, 400) > 0
    assert half.estimated_cost == pytest.approx(full.estimated_cost * BATCH_DISCOUNT, abs=1e-6)
    assert half.batch_api and not full.batch_api
    assert half.table == full.table == table()


@pytest.mark.parametrize(
    "body",
    [{}, {"choices": []}, {"choices": "x"}, {"choices": [None]}, [], "text"],
    ids=["empty", "no-choices", "choices-str", "choice-none", "list", "str"],
)
def test_parse_rejects_malformed_bodies(body):
    with pytest.raises(LlmInvalidOutput, match="no choices"):
        parse_chat_response(body, model="a/b", label="p1")  # type: ignore[arg-type]


def test_parse_refusal_and_missing_usage():
    with pytest.raises(LlmRefusal, match="nope"):
        parse_chat_response(completion_body(refusal="nope"), model="a/b", label="p1")
    body = completion_body(parsed=table())
    del body["usage"]
    result = parse_chat_response(body, model="openai/gpt-4o", label="p1")
    assert (result.input_tokens, result.output_tokens, result.estimated_cost) == (0, 0, 0.0)
