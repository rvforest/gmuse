"""Stable operational error categories for eval result artifacts."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from litellm.exceptions import (
    APIConnectionError,
    AuthenticationError,
    ContextWindowExceededError,
    InternalServerError,
    RateLimitError,
    ServiceUnavailableError,
    Timeout,
)

from gmuse.exceptions import (
    CredentialError,
    LLMError,
    NoStagedChangesError,
    NotAGitRepositoryError,
)

ErrorCategory = Literal[
    "authentication",
    "rate_limit",
    "timeout",
    "network",
    "provider_unavailable",
    "context_length",
    "empty_response",
    "fixture_setup",
    "unknown",
]


@dataclass(frozen=True, slots=True)
class OperationalError:
    """Serializable operational failure independent of message validation."""

    category: ErrorCategory
    message: str
    exception_type: str

    def as_dict(self) -> dict[str, str]:
        """Return JSON-compatible error metadata."""
        return {
            "category": self.category,
            "message": self.message,
            "exception_type": self.exception_type,
        }


class OperationalFailure(RuntimeError):
    """A safe exception for native framework error events."""

    def __init__(self, error: OperationalError) -> None:
        """Keep the classified cause without retaining provider exception text."""
        super().__init__(error.message)
        self.error = error


def classify_error(error: BaseException) -> OperationalError:
    """Translate provider and fixture failures into deterministic categories.

    Args:
        error: Exception raised during fixture setup or candidate generation.
    """
    if isinstance(error, OperationalFailure):
        return error.error
    if (
        isinstance(error, (NoStagedChangesError, NotAGitRepositoryError))
        or type(error).__name__ == "ReconstructionError"
    ):
        return OperationalError(
            "fixture_setup", failure_guidance("fixture_setup"), type(error).__name__
        )
    category = _structured_category(error)
    if category is None and error.__cause__ is not None:
        return classify_error(error.__cause__)
    if category is None:
        category = _text_category(str(error).lower())
        if (
            category == "unknown"
            and isinstance(error, LLMError)
            and "empty" in str(error).lower()
        ):
            category = "empty_response"
    name = type(error).__name__
    return OperationalError(category, failure_guidance(category), name)


def _structured_category(error: BaseException) -> ErrorCategory | None:
    """Prefer provider error types and HTTP status over exception prose."""
    if isinstance(error, ContextWindowExceededError):
        return "context_length"
    if isinstance(error, (CredentialError, AuthenticationError)):
        return "authentication"
    if isinstance(error, RateLimitError):
        return "rate_limit"
    if isinstance(error, (TimeoutError, Timeout)):
        return "timeout"
    if isinstance(error, APIConnectionError):
        return "network"
    if isinstance(error, (ServiceUnavailableError, InternalServerError)):
        return "provider_unavailable"
    return _status_category(getattr(error, "status_code", None))


def _status_category(status: object) -> ErrorCategory | None:
    """Classify supported HTTP failures without interpreting token counts."""
    if status in (401, 403):
        return "authentication"
    if status == 429:
        return "rate_limit"
    if status in (500, 502, 503, 504):
        return "provider_unavailable"
    return None


def _text_category(text: str) -> ErrorCategory:
    """Classify unstructured failures, requiring HTTP context for numeric codes."""
    if any(
        marker in text
        for marker in ("context length", "context_length", "maximum context")
    ):
        return "context_length"
    if any(
        marker in text
        for marker in ("api key", "authentication", "unauthorized", "forbidden")
    ):
        return "authentication"
    if any(
        marker in text for marker in ("rate limit", "ratelimit", "too many requests")
    ):
        return "rate_limit"
    if "timeout" in text or "timed out" in text:
        return "timeout"
    if any(
        marker in text for marker in ("service unavailable", "overloaded", "outage")
    ):
        return "provider_unavailable"
    match = re.search(
        r"\b(?:http(?:/\d(?:\.\d)?)?|status(?:[\s_-]+code)?|error(?:[\s_-]+code)?)\s*[:=]?\s*(401|403|429|500|502|503|504)\b",
        text,
    )
    if match is not None:
        category = _status_category(int(match[1]))
        assert category is not None
        return category
    if any(
        marker in text for marker in ("network", "connection", "dns", "unreachable")
    ):
        return "network"
    if "empty response" in text or "empty completion" in text:
        return "empty_response"
    if "fixture" in text:
        return "fixture_setup"
    return "unknown"


__all__ = ["ErrorCategory", "OperationalError", "classify_error"]


SHARED_FAILURES = {"authentication", "rate_limit", "network", "provider_unavailable"}


def failure_guidance(category: str) -> str:
    """Return credential-safe cause and remediation for an operational category."""
    return {
        "authentication": "Credentials missing or rejected. Check gmuse auth status and provider credentials.",
        "rate_limit": "Provider rate limit reached. Wait for quota recovery or reduce request volume.",
        "timeout": "Request timed out. Check connectivity and provider latency before retrying.",
        "network": "Provider connection failed. Check connectivity and provider status.",
        "provider_unavailable": "Provider unavailable. Check provider status and retry later.",
        "context_length": "Provider context limit exceeded. Reduce diff or context size.",
        "empty_response": "Provider returned an empty response. Check model support and retry.",
        "fixture_setup": "Fixture reconstruction failed. Validate the suite and check Git availability.",
        "missing_generated_message": "Saved candidate message is missing. Regenerate candidates with the current runner.",
        "judge_parse_error": "Judge response failed rubric validation. Review the judge transcript and token limit.",
    }.get(
        category,
        "Execution failed. Check model configuration and local assets before retrying.",
    )
