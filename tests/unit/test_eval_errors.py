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
