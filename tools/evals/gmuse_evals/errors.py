"""Stable operational error categories for eval result artifacts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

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
    if error.__cause__ is not None:
        return classify_error(error.__cause__)
    text = str(error).lower()
    name = type(error).__name__
    if isinstance(error, (CredentialError,)) or any(
        marker in text
        for marker in ("api key", "authentication", "unauthorized", "forbidden")
    ):
        category: ErrorCategory = "authentication"
    elif any(
        marker in text
        for marker in ("rate limit", "ratelimit", "too many requests", "429")
    ):
        category = "rate_limit"
    elif isinstance(error, TimeoutError) or "timeout" in text or "timed out" in text:
        category = "timeout"
    elif any(
        marker in text
        for marker in (
            "503",
            "502",
            "500",
            "service unavailable",
            "overloaded",
            "outage",
        )
    ):
        category = "provider_unavailable"
    elif any(
        marker in text for marker in ("network", "connection", "dns", "unreachable")
    ):
        category = "network"
    elif any(
        marker in text
        for marker in ("context length", "context_length", "maximum context")
    ):
        category = "context_length"
    elif "empty response" in text or "empty completion" in text:
        category = "empty_response"
    elif (
        isinstance(error, (NoStagedChangesError, NotAGitRepositoryError))
        or "fixture" in text
        or name == "ReconstructionError"
    ):
        category = "fixture_setup"
    elif isinstance(error, LLMError) and "empty" in text:
        category = "empty_response"
    else:
        category = "unknown"
    return OperationalError(category, failure_guidance(category), name)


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
        "judge_parse_error": "Judge response failed rubric validation. Review the judge transcript and token limit.",
    }.get(
        category,
        "Execution failed. Check model configuration and local assets before retrying.",
    )
