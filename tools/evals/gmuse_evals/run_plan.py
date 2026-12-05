"""Run-plan construction and configuration resolution for maintainer evals."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import math
from typing import Any, Literal

from gmuse.config import DEFAULTS

from .models import EvalCase, EvalFixture
from .results import ResolvedCase, SuiteValidationResult

RunMode = Literal["check", "live"]


class RunPlanError(ValueError):
    """Raised when a validated suite cannot produce a safe run plan.

    Example:
        >>> raise RunPlanError("no cases")
        Traceback (most recent call last):
        ...
        RunPlanError: no cases
    """


@dataclass(frozen=True, slots=True)
class EffectiveGenerationConfig:
    """Generation settings resolved for one case/format/model entry.

    Attributes:
        format: Message format supported by the source case.
        history_depth: Number of fixture history commits to include as context.
        include_branch: Whether to include sanitized fixture branch context.
        hint: Optional user guidance included in the prompt.
        repository_instructions: Optional .gmuse file content for the fixture.
        max_chars: Optional generated-message character limit.
        model: Provider model ID, or None for deterministic check entries.
        temperature: Provider sampling temperature.
        max_tokens: Per-response output token limit, not a run-wide budget.
        max_diff_bytes: Staged-diff byte limit before production truncation.
        timeout: Provider request timeout in seconds.

    Example:
        >>> config = EffectiveGenerationConfig(
        ...     format="freeform", history_depth=0, include_branch=False,
        ...     hint=None, repository_instructions=None, max_chars=None,
        ...     model=None, temperature=0.7, max_tokens=500,
        ...     max_diff_bytes=20000, timeout=30,
        ... )
        >>> config.as_dict()["format"]
        'freeform'
    """

    format: str
    history_depth: int
    include_branch: bool
    hint: str | None
    repository_instructions: str | None
    max_chars: int | None
    model: str | None
    temperature: float
    max_tokens: int
    max_diff_bytes: int
    timeout: int

    def as_dict(self) -> dict[str, object]:
        """Return stable JSON-compatible generation metadata."""
        return {
            "format": self.format,
            "history_depth": self.history_depth,
            "include_branch": self.include_branch,
            "hint_present": bool(self.hint),
            "repository_instructions_present": bool(self.repository_instructions),
            "max_chars": self.max_chars,
            "model": self.model,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "max_diff_bytes": self.max_diff_bytes,
            "timeout": self.timeout,
        }


@dataclass(frozen=True, slots=True)
class RunEntry:
    """One stable case/format/model execution entry.

    Attributes:
        entry_id: Identity composed from case ID, format, and model, using
            ``deterministic-check`` in place of a model for check entries.
        resolved_case: Validated case and its resolved fixture, profile, and
            rubric assets.
        generation: Effective settings used for this entry's generation call.
        candidate_kind: ``deterministic_check`` for offline output or
            ``live_model`` for provider-generated output.

    Example:
        >>> from .validate import validate_suite
        >>> plan = build_run_plan(validate_suite("evals", "smoke"), mode="check")
        >>> plan.entries[0].candidate_kind
        'deterministic_check'
    """

    entry_id: str
    resolved_case: ResolvedCase
    generation: EffectiveGenerationConfig
    candidate_kind: Literal["deterministic_check", "live_model"]

    @property
    def case(self) -> EvalCase:
        """Return the source case configuration."""
        return self.resolved_case.case

    @property
    def case_id(self) -> str:
        """Return the stable case ID."""
        return self.case.id

    @property
    def fixture(self) -> EvalFixture:
        """Return the resolved fixture."""
        return self.resolved_case.fixture

    @property
    def model(self) -> str | None:
        """Return the selected model, if this is a live entry."""
        return self.generation.model


@dataclass(frozen=True, slots=True)
class RunPlan:
    """Resolved execution plan for one suite and one run mode.

    Attributes:
        mode: ``check`` for deterministic output or ``live`` for provider calls.
        suite_id: Source suite identifier.
        suite_version: Source suite revision as a string.
        entries: Selected entries ordered by validated case, format, then model.
        max_samples: Maximum number of entries allowed for this run.
        overrides: Caller-provided generation overrides. Non-None values take
            precedence over case or fixture settings and production defaults.
        capture_judge_evidence: Whether the live selection can save curated evidence.

    Example:
        >>> from .validate import validate_suite
        >>> plan = build_run_plan(validate_suite("evals", "smoke"), mode="check")
        >>> plan.mode
        'check'
    """

    mode: RunMode
    suite_id: str
    suite_version: str
    entries: tuple[RunEntry, ...]
    max_samples: int | None = None
    overrides: dict[str, Any] = field(default_factory=dict)
    capture_judge_evidence: bool = False

    @property
    def selected_case_ids(self) -> tuple[str, ...]:
        """Return ordered unique case IDs represented by the plan."""
        return tuple(dict.fromkeys(entry.case_id for entry in self.entries))

    @property
    def models(self) -> tuple[str, ...]:
        """Return ordered unique live model IDs."""
        return tuple(
            dict.fromkeys(entry.model for entry in self.entries if entry.model)
        )


def _effective_config(
    item: ResolvedCase,
    format_name: str,
    model: str | None,
    overrides: dict[str, Any],
) -> EffectiveGenerationConfig:
    """Resolve case, fixture, and CLI values with explicit precedence."""
    case = item.case
    fixture = item.fixture

    def value(key: str, default: Any) -> Any:
        if key in overrides and overrides[key] is not None:
            return overrides[key]
        return default

    config = EffectiveGenerationConfig(
        format=str(value("format", format_name)),
        history_depth=int(
            value(
                "history_depth",
                case.history_depth
                if case.history_depth is not None
                else DEFAULTS["history_depth"],
            )
        ),
        include_branch=bool(value("include_branch", case.include_branch)),
        hint=value("hint", case.user_hint),
        repository_instructions=value(
            "repository_instructions", fixture.repository_instructions
        ),
        max_chars=value("max_chars", case.max_chars),
        model=model,
        temperature=float(value("temperature", DEFAULTS["temperature"])),
        max_tokens=int(value("max_tokens", DEFAULTS["max_tokens"])),
        max_diff_bytes=int(value("max_diff_bytes", DEFAULTS["max_diff_bytes"])),
        timeout=int(value("timeout", DEFAULTS["timeout"])),
    )

    if not 0 <= config.history_depth <= 50:
        raise RunPlanError("history_depth must be between 0 and 50")
    if not math.isfinite(config.temperature) or not 0 <= config.temperature <= 2:
        raise RunPlanError("temperature must be between 0 and 2")
    if config.max_tokens <= 0 or config.max_diff_bytes <= 0 or config.timeout <= 0:
        raise RunPlanError("max_tokens, max_diff_bytes, and timeout must be positive")
    if config.max_chars is not None and config.max_chars <= 0:
        raise RunPlanError("max_chars must be positive")
    return config


def _entry_id(case_id: str, format_name: str, model: str | None) -> str:
    """Build a stable, filesystem-safe identity for one matrix cell."""
    candidate = model or "deterministic-check"
    return f"{case_id}:{format_name}:{candidate}"


def build_run_plan(
    validated: SuiteValidationResult,
    *,
    mode: RunMode,
    models: tuple[str, ...] = (),
    formats: tuple[str, ...] = (),
    overrides: dict[str, Any] | None = None,
    max_samples: int | None = None,
) -> RunPlan:
    """Expand a validated suite into ordered case/format/model entries.

    Reject a selection above the sample cap before any execution.

    Args:
        validated: The spec-009 suite validation result.
        mode: ``check`` for deterministic output or ``live`` for providers.
        models: Live model IDs. Check mode forbids them.
        formats: Formats to use for every selected case, in the given order.
            Each format must be supported by every case. Empty uses each
            case's declared formats.
        overrides: Non-None generation overrides take precedence over case
            settings, fixture instructions, and production defaults.
        max_samples: Positive upper bound on the selected matrix. Required in live mode.

    Returns:
        A plan ordered by validated case, format, then model.

    Raises:
        RunPlanError: If validation, selection, or the sample cap are invalid.

    Example:
        >>> from .validate import validate_suite
        >>> validated = validate_suite("evals", "smoke")
        >>> len(build_run_plan(validated, mode="check").entries)
        5
    """
    if mode not in {"check", "live"}:
        raise RunPlanError("mode must be either 'check' or 'live'")
    if validated.suite is None or validated.report.status != "passed":
        details = "; ".join(issue.render() for issue in validated.report.errors)
        raise RunPlanError(f"suite validation failed: {details or 'unknown error'}")
    if not validated.resolved_cases:
        raise RunPlanError("no matching cases were selected")
    if mode == "check" and models:
        raise RunPlanError("--model is only valid with --mode live")
    if mode == "live" and not models:
        raise RunPlanError("--model is required with --mode live")

    if mode == "live" and max_samples is None:
        raise RunPlanError("--limit-samples is required with --mode live")
    if max_samples is not None and max_samples < 1:
        raise RunPlanError("--limit-samples must be greater than zero")
    if any(not model.strip() for model in models) or len(set(models)) != len(models):
        raise RunPlanError("model identifiers must be nonempty and unique")
    resolved_overrides = dict(overrides or {})
    capture_judge_evidence = (
        mode == "live"
        and not {"hint", "repository_instructions"}.intersection(resolved_overrides)
        and all(item.fixture.origin == "synthetic" for item in validated.resolved_cases)
    )
    entries: list[RunEntry] = []
    selected_models = models or (None,)
    for item in validated.resolved_cases:
        case_formats = formats or tuple(item.case.formats)
        for format_name in case_formats:
            if format_name not in item.case.formats:
                raise RunPlanError(
                    f"format '{format_name}' is not supported by case '{item.case.id}'"
                )
            for model in selected_models:
                candidate_kind = (
                    "deterministic_check" if mode == "check" else "live_model"
                )
                generation = _effective_config(
                    item, format_name, model, resolved_overrides
                )
                entries.append(
                    RunEntry(
                        entry_id=_entry_id(item.case.id, format_name, model),
                        resolved_case=item,
                        generation=generation,
                        candidate_kind=candidate_kind,
                    )
                )

    if not entries:
        raise RunPlanError("no matching cases or formats were selected")
    if max_samples is not None and len(entries) > max_samples:
        raise RunPlanError(
            f"Selected samples {len(entries)} exceed --limit-samples {max_samples}."
        )
    return RunPlan(
        mode=mode,
        suite_id=validated.suite.id,
        suite_version=str(validated.suite.revision),
        entries=tuple(entries),
        max_samples=max_samples,
        overrides=resolved_overrides,
        capture_judge_evidence=capture_judge_evidence,
    )


__all__ = [
    "EffectiveGenerationConfig",
    "RunEntry",
    "RunMode",
    "RunPlan",
    "RunPlanError",
    "build_run_plan",
]
