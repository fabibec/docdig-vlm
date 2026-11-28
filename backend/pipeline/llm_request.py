"""The one place that builds an LLM request and reads an LLM response.

Realtime (``/v1/chat/completions``) and the OpenAI Batch API (one JSONL line per page) send the exact same
body from ``build_chat_request`` and parse the returned body with ``parse_chat_response``, so both modes
produce identical ``ExtractionResult``s (apart from the batch price discount).
"""

import base64
import json
import logging
import math
from pathlib import Path
from typing import Any

from genai_prices import Usage, calc_price
from openai.lib._parsing._completions import type_to_response_format_param
from pydantic import ValidationError

from backend.pipeline.models.llm_responses import ExtractionResult, PageTable

log = logging.getLogger(__name__)

BATCH_DISCOUNT = 0.5  # Batch APIs bill about half the realtime token price (used when no cost is reported)
USER_TEXT = "Extract the table."


class LlmRefusal(RuntimeError):
    """The model refused to answer; raised instead of exiting so the caller can mark the doc as failed."""


class LlmInvalidOutput(RuntimeError):
    """The response is cut off, filtered, or does not match the ``PageTable`` schema."""


def encode_image(path: Path, mime: str = "image/jpeg", detail: str = "high") -> dict:
    b64 = base64.b64encode(path.read_bytes()).decode()
    return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}", "detail": detail}}


def response_format() -> dict:
    """``PageTable`` as a strict JSON schema (the same schema ``client.beta.chat.completions.parse`` sends)."""
    fmt = type_to_response_format_param(PageTable)
    if not isinstance(fmt, dict):  # NotGiven is only returned for a missing type
        raise TypeError("PageTable produced no response format")
    return dict(fmt)


def build_chat_request(
    *,
    model: str,
    prompt: str,
    image: Path,
    reasoning_effort: str | None = None,
    seed: int | None = None,
    max_completion_tokens: int | None = None,
) -> dict[str, Any]:
    """The JSON body of one ``POST /v1/chat/completions`` for one cropped page. Pure apart from reading ``image``."""
    body: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": prompt},
            {"role": "user", "content": [{"type": "text", "text": USER_TEXT}, encode_image(image)]},
        ],
        "response_format": response_format(),
    }
    if reasoning_effort is not None:
        body["reasoning_effort"] = reasoning_effort
    if seed is not None:
        body["seed"] = seed
    if max_completion_tokens is not None:
        body["max_completion_tokens"] = max_completion_tokens  # incl. reasoning tokens (OpenAI + OpenRouter)
    return body


def estimate_cost(provider_id: str, model_ref: str, input_tokens: int, output_tokens: int, ctx=None) -> float:
    """Price of one call in $ via genai-prices; 0.0 (with a warning) for models it doesn't know yet."""
    try:
        price = calc_price(
            Usage(input_tokens=input_tokens, output_tokens=output_tokens), model_ref=model_ref, provider_id=provider_id
        )
    except LookupError:
        log.warning("No price known for %s/%s, cost recorded as 0", provider_id, model_ref, extra=ctx or {})
        return 0.0
    return round(float(price.total_price), 6)


def reported_cost(usage: object) -> float | None:
    """``usage.cost`` in $ if the provider sent a valid one (OpenRouter does), else None."""
    cost = usage.get("cost") if isinstance(usage, dict) else None
    if isinstance(cost, int | float) and not isinstance(cost, bool) and math.isfinite(cost) and cost >= 0:
        return float(cost)
    return None


def parse_chat_response(
    body: dict[str, Any], *, model: str, label: str, batch_api: bool = False, ctx: dict | None = None
) -> ExtractionResult:
    """A ``/v1/chat/completions`` response body (realtime ``completion.model_dump()`` or a Batch API output
    line's ``response.body``) -> ``ExtractionResult``. ``model`` is ``provider/model``.

    Cost: the provider's ``usage.cost`` when it reports one (OpenRouter), else the genai-prices estimate
    (× ``BATCH_DISCOUNT`` for batch lines).

    Raises ``LlmRefusal`` or ``LlmInvalidOutput``; ``label`` (e.g. the image name) goes into the message.
    """
    ctx = {**(ctx or {}), "model": model}
    choices = body.get("choices") if isinstance(body, dict) else None
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        log.warning("LLM response for %s has no choices", label, extra=ctx)
        raise LlmInvalidOutput(f"{label}: response has no choices")
    choice = choices[0]
    msg = choice.get("message") or {}
    if refusal := msg.get("refusal"):
        log.warning("LLM refused %s: %s", label, refusal, extra=ctx)
        raise LlmRefusal(f"{label}: {refusal}")
    finish = choice.get("finish_reason")
    if finish in ("length", "content_filter"):
        log.warning("LLM output for %s ended with finish_reason=%s", label, finish, extra=ctx)
        raise LlmInvalidOutput(f"{label}: output ended early (finish_reason={finish})")
    content = msg.get("content")
    if not content:
        log.warning("LLM returned no output for %s", label, extra=ctx)
        raise LlmRefusal(f"{label}: no parsed output")
    try:
        table = PageTable.model_validate_json(content)
    except ValidationError as e:
        log.warning("LLM output for %s does not match the schema (%d errors)", label, e.error_count(), extra=ctx)
        raise LlmInvalidOutput(f"{label}: output does not match the PageTable schema") from e

    usage = body.get("usage") or {}
    if not usage:
        log.warning("LLM response for %s has no token usage, cost recorded as 0", label, extra=ctx)
    input_tokens = int(usage.get("prompt_tokens") or 0)
    # completion_tokens already includes reasoning tokens (completion_tokens_details is only a breakdown).
    output_tokens = int(usage.get("completion_tokens") or 0)
    provider_id, _, model_ref = model.partition("/")
    reported = reported_cost(usage)
    if reported is not None:
        cost = round(reported, 6)  # what the provider billed (OpenRouter: always reported, incl. the batch price)
    else:
        cost = estimate_cost(provider_id, model_ref, input_tokens, output_tokens, ctx)
        if batch_api:
            cost = round(cost * BATCH_DISCOUNT, 6)
    return ExtractionResult(
        source=model,
        table=table,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        estimated_cost=cost,
        cost_reported=reported is not None,
        batch_api=batch_api,
    )


def dumps_line(custom_id: str, body: dict[str, Any]) -> bytes:
    """One Batch API input line (JSONL) for ``body``."""
    line = {"custom_id": custom_id, "method": "POST", "url": "/v1/chat/completions", "body": body}
    return json.dumps(line, ensure_ascii=False, separators=(",", ":")).encode() + b"\n"
