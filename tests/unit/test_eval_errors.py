"""Operational categories remain useful without exposing provider exceptions."""

import pytest

from tools.evals.gmuse_evals.errors import (
    OperationalFailure,
    classify_error,
)
from tools.evals.gmuse_evals.git_reconstruct import ReconstructionError


@pytest.mark.parametrize(
    "message,category",
    [
        ("authentication failed: private-token", "authentication"),
        ("429 rate limit: private-token", "rate_limit"),
        ("503 service unavailable: private-token", "provider_unavailable"),
        ("connection failed: private-token", "network"),
        ("request timed out: private-token", "timeout"),
        ("maximum context length: private-token", "context_length"),
        ("empty response: private-token", "empty_response"),
    ],
)
def test_operational_diagnostics_do_not_expose_provider_text(message, category):
    error = classify_error(RuntimeError(message))
    assert error.category == category
    assert "private-token" not in str(error.as_dict())
    assert classify_error(OperationalFailure(error)) == error


def test_provider_cause_survives_generic_wrapper():
    wrapper = RuntimeError("Failed to generate. Check API key.")
    wrapper.__cause__ = TimeoutError("private-provider-body")
    error = classify_error(wrapper)
    assert error.category == "timeout"
    assert "private-provider-body" not in error.message


def test_fixture_scope_survives_subprocess_cause():
    wrapper = ReconstructionError("git init failed")
    wrapper.__cause__ = FileNotFoundError("git missing")
    assert classify_error(wrapper).category == "fixture_setup"


@pytest.mark.parametrize(
    "token_count", ["15002", "150000", "4290", "5020", "5030", "500"]
)
def test_context_token_counts_are_not_shared_provider_failures(token_count):
    from tools.evals.gmuse_evals.errors import SHARED_FAILURES

    error = classify_error(
        RuntimeError(
            f"maximum context length is 4096 tokens, but your messages resulted in {token_count} tokens"
        )
    )
    assert error.category == "context_length"
    assert error.category not in SHARED_FAILURES


@pytest.mark.parametrize(
    "status,category",
    [
        (401, "authentication"),
        (403, "authentication"),
        (429, "rate_limit"),
        (500, "provider_unavailable"),
        (502, "provider_unavailable"),
        (503, "provider_unavailable"),
    ],
)
def test_structured_status_takes_precedence_over_unrelated_text(status, category):
    class ProviderError(Exception):
        status_code = status

    error = ProviderError("body mentions context length and 4290 tokens")
    assert classify_error(error).category == category


@pytest.mark.parametrize(
    "text,category",
    [
        ("HTTP 503", "provider_unavailable"),
        ("HTTP/1.1 502", "provider_unavailable"),
        ("Error code: 500", "provider_unavailable"),
        ("status_code=429", "rate_limit"),
        ("HTTP 4290", "unknown"),
        ("HTTP 15002", "unknown"),
        ("unexpected response after 500 tokens", "unknown"),
        ("unexpected response after 4290 tokens", "unknown"),
    ],
)
def test_numeric_fallback_requires_an_http_status(text, category):
    assert classify_error(RuntimeError(text)).category == category


def test_typed_provider_error_takes_precedence_over_generic_cause():
    from litellm.exceptions import ContextWindowExceededError

    error = ContextWindowExceededError(
        message="150000 tokens", model="fixture", llm_provider="openai"
    )
    error.__cause__ = RuntimeError("HTTP 500")
    assert classify_error(error).category == "context_length"


@pytest.mark.parametrize(
    "exception_name,category",
    [
        ("AuthenticationError", "authentication"),
        ("RateLimitError", "rate_limit"),
        ("Timeout", "timeout"),
        ("APIConnectionError", "network"),
        ("InternalServerError", "provider_unavailable"),
        ("ServiceUnavailableError", "provider_unavailable"),
    ],
)
def test_provider_exception_types_preserve_categories(exception_name, category):
    import litellm.exceptions

    error_type = getattr(litellm.exceptions, exception_name)
    error = error_type(
        message="private-provider-body", model="fixture", llm_provider="openai"
    )
    error.__cause__ = RuntimeError("generic request failure")
    result = classify_error(error)
    assert result.category == category
    assert "private-provider-body" not in result.message
