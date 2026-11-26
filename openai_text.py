"""Shared text generation through the OpenAI Responses API."""

import os

import requests


QUICK_MODEL = "gpt-5.4-mini"


def generate_text(
    prompt: str,
    *,
    model: str,
    timeout: float,
    max_output_tokens: int,
    instructions: str | None = None,
    reasoning_effort: str | None = None,
) -> str:
    key = os.environ.get("OPENAI_API_KEY", "").strip()
    if not key:
        raise RuntimeError("OPENAI_API_KEY not configured")

    body = {"model": model, "input": prompt, "max_output_tokens": max_output_tokens, "store": False}
    if instructions:
        body["instructions"] = instructions
    if reasoning_effort:
        body["reasoning"] = {"effort": reasoning_effort}

    response = requests.post(
        "https://api.openai.com/v1/responses",
        headers={"Authorization": f"Bearer {key}"},
        json=body,
        timeout=timeout,
    )
    if not response.ok:
        raise RuntimeError(f"OpenAI {model} returned HTTP {response.status_code}")

    data = response.json()
    text = "".join(
        part.get("text", "")
        for item in data.get("output", [])
        if item.get("type") == "message"
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    ).strip()
    if not text:
        raise RuntimeError(f"OpenAI {model} returned no text (status={data.get('status')})")
    if data.get("status") == "incomplete":
        print(f"[openai] {model} incomplete: {data.get('incomplete_details')}", flush=True)
    return text


def quick_text(
    prompt: str,
    model: str = QUICK_MODEL,
    *,
    timeout: float,
    instructions: str | None = None,
    max_output_tokens: int,
) -> str:
    return generate_text(
        prompt,
        model=model,
        timeout=timeout,
        max_output_tokens=max_output_tokens,
        instructions=instructions,
        reasoning_effort="none" if model.startswith("gpt-5") else None,
    )
