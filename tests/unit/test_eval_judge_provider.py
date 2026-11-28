"""Verify the native judge's retry bound against the locked OpenAI SDK."""

import asyncio
import json

import httpx
import pytest
from inspect_ai.model import GenerateConfig
from openai import AsyncOpenAI, RateLimitError

from tools.evals.gmuse_evals import judge_provider


def test_openai_judge_does_not_retry_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    requests: list[httpx.Request] = []

    def rate_limit(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            429, json={"error": {"message": "Rate limit", "type": "rate_limit_error"}}
        )

    def mocked_client(*, api_key, base_url, max_retries):
        return AsyncOpenAI(
            api_key="fixture-only",
            base_url="https://example.invalid/v1",
            max_retries=max_retries,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(rate_limit)),
        )

    monkeypatch.setattr(judge_provider, "AsyncOpenAI", mocked_client)
    model = judge_provider.get_judge_model("openai/gpt-4.1-mini")
    with pytest.raises(RateLimitError):
        asyncio.run(
            model.generate(
                "Judge a synthetic fixture",
                config=GenerateConfig(max_retries=0, timeout=2, max_tokens=64),
            )
        )

    assert len(requests) == 1
    assert requests[0].url.path == "/v1/chat/completions"
    assert "temperature" not in json.loads(requests[0].content)
