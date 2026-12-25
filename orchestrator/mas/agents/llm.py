from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import TypeVar

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_openai import ChatOpenAI
from pydantic import BaseModel

from mas.config import AgentModelConfig

T = TypeVar("T", bound=BaseModel)


def build_chat_model(cfg: AgentModelConfig, schema: type[BaseModel] | None = None) -> ChatOpenAI:
    if schema is not None:
        response_format = {
            "type": "json_schema",
            "json_schema": {
                "name": schema.__name__,
                "schema": schema.model_json_schema(),
            },
        }
    else:
        response_format = {"type": "json_object"}
    return ChatOpenAI(
        model=cfg.model,
        base_url=cfg.base_url,
        api_key=cfg.resolve_api_key(),
        temperature=cfg.temperature,
        max_tokens=cfg.max_tokens,
        frequency_penalty=0.0,
        timeout=120.0,
        max_retries=0,
        model_kwargs={"response_format": response_format},
        stream_usage=True,
    )


def strip_code_fences(content: str) -> str:
    """Remove accidental outer markdown code fences returned by smaller OSS models."""
    stripped = content.strip()
    match = re.match(r"^```[a-zA-Z0-9_-]*\n(.*)\n```$", stripped, flags=re.DOTALL)
    if match:
        return match.group(1) + "\n"
    return content


def _extract_json(raw: str) -> dict:
    """Robustly extract a JSON object from an OSS model response (handles markdown fences)."""
    text = raw.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, flags=re.DOTALL)
    if fence:
        return json.loads(fence.group(1))
    start = text.find("{")
    end = text.rfind("}")
    if start != -1 and end != -1 and end > start:
        return json.loads(text[start : end + 1])
    return json.loads(text)


def invoke_structured(
    cfg: AgentModelConfig,
    schema: type[T],
    system_prompt: str,
    user_prompt: str,
    *,
    raw_output_path: Path | None = None,
) -> tuple[T, dict[str, int]]:
    """Invoke an OpenAI-compatible OSS model and parse output into a Pydantic schema.

    Uses native `json_schema` response_format (supported by Ollama/vLLM/llama.cpp)
    and optionally writes the raw response before validation for debugging.
    """
    llm = build_chat_model(cfg, schema=schema)
    schema_json = json.dumps(schema.model_json_schema(), indent=2)
    full_system = (
        f"{system_prompt}\n\n"
        "You MUST respond with a single valid JSON object matching this schema exactly "
        "(no extra commentary outside JSON):\n"
        f"{schema_json}"
    )

    start = time.monotonic()
    chunks: list[str] = []
    total_chars = 0
    max_chars = max(cfg.max_tokens * 6, 4000)
    prompt_tokens = 0
    completion_tokens = 0
    last_dot = start
    try:
        for chunk in llm.stream(
            [
                SystemMessage(content=full_system),
                HumanMessage(content=user_prompt),
            ]
        ):
            text = chunk.content if isinstance(chunk.content, str) else ""
            if text:
                chunks.append(text)
                total_chars += len(text)
            usage = getattr(chunk, "usage_metadata", None) or {}
            if usage:
                prompt_tokens = int(usage.get("input_tokens", prompt_tokens) or prompt_tokens)
                completion_tokens = int(usage.get("output_tokens", completion_tokens) or completion_tokens)
            now = time.monotonic()
            if total_chars > max_chars:
                raise TimeoutError(
                    f"Model {cfg.model} exceeded {max_chars} chars (likely repetition loop)."
                )
            if now - start > 120.0:
                raise TimeoutError(
                    f"Model {cfg.model} exceeded 120s wall-clock generation limit."
                )
            if now - last_dot >= 5.0:
                print(f"  ...still generating ({now - start:.0f}s, {total_chars} chars)", flush=True)
                last_dot = now
    finally:
        if raw_output_path is not None:
            raw_output_path.parent.mkdir(parents=True, exist_ok=True)
            raw_output_path.write_text("".join(chunks), encoding="utf-8")

    duration_ms = int((time.monotonic() - start) * 1000)
    content = "".join(chunks)
    parsed = schema.model_validate(_extract_json(content))

    meta = {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "duration_ms": duration_ms,
    }
    return parsed, meta
