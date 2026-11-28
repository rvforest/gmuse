"""Exercise LiteLLM's OpenAI route with an in-memory rate-limited transport."""

import asyncio
import json

import httpx
import pytest
from inspect_ai.model import GenerateConfig
from litellm import RateLimitError
from litellm.llms.openai.openai import OpenAIChatCompletion

from tools.evals.gmuse_evals.judge_provider import get_judge_model


def test_litellm_judge_does_not_retry_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def rate_limit(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            429, json={"error": {"message": "Rate limit", "type": "rate_limit_error"}}
        )

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-only")
    monkeypatch.setenv("OPENAI_API_BASE", "https://example.invalid/v1")

    async def judge() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(rate_limit)
        ) as client:
            monkeypatch.setattr(
                OpenAIChatCompletion,
                "_get_async_http_client",
                staticmethod(lambda **_: client),
            )
            model = get_judge_model("openai/gpt-4.1-mini")
            await model.generate(
                "Judge a synthetic fixture",
                config=GenerateConfig(max_retries=0, timeout=2, max_tokens=64),
            )

    with pytest.raises(RateLimitError):
        asyncio.run(judge())

    assert len(requests) == 1
    assert requests[0].url.path == "/v1/chat/completions"
    assert "temperature" not in json.loads(requests[0].content)
