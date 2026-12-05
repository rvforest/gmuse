"""Evaluate saved candidates with deterministic checks."""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import asdict
from hashlib import sha256
from typing import Any

from pydantic import BaseModel, ValidationError

from .deterministic_checks import run_deterministic_checks
from .errors import classify_error
from .judge import (
    JudgeConfiguration,
    JudgeResponseError,
    build_judge_prompt,
    parse_judge_response,
)
from .results import ResolvedCase
from .scoring_evidence import JUDGE_EVIDENCE_KEY, JudgeEvidence
from .taxonomy import SCORING_SCHEMA_VERSION, TAXONOMY_VERSION


_SOURCE_SAMPLE_FIELDS = (
    "entry_id",
    "case_id",
    "case_revision",
    "fixture_id",
    "fixture_revision",
    "fixture_digest",
    "staged_diff_digest",
    "candidate_kind",
    "candidate_model",
    "generation_config",
    "prompt_hash",
    "prompt_sha256",
)


def stable_asset_digest(asset: BaseModel) -> str:
    """Hash a model's canonical JSON representation.

    Args:
        asset: A validated profile or rubric model.

    Returns:
        Lowercase SHA-256 digest of sorted, compact JSON.

    Example:
        >>> class Asset(BaseModel):
        ...     value: str
        >>> len(stable_asset_digest(Asset(value="one")))
        64
    """
    payload = json.dumps(
        asset.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=True,
    ).encode("utf-8")
    return sha256(payload).hexdigest()


def _matches_case(sample: Mapping[str, object], case: ResolvedCase) -> bool:
    expected = {
        "case_id": case.case.id,
        "case_revision": case.case.revision,
        "fixture_id": case.fixture.id,
        "fixture_revision": case.fixture.revision,
        "fixture_digest": case.fixture.expected_staged_diff_sha256,
        "staged_diff_digest": case.fixture.expected_staged_diff_sha256,
        "rubric_id": case.rubric.id,
        "rubric_version": case.rubric.revision,
    }
    return all(sample.get(key) == value for key, value in expected.items())


def score_deterministic(
    sample_metadata: Mapping[str, object],
    run_metadata: Mapping[str, object],
    resolved_case: ResolvedCase | None,
) -> dict[str, Any]:
    """Describe offline scoring for a single saved Inspect candidate.

    Args:
        sample_metadata: Original runner metadata, including validation and output.
        run_metadata: Source run metadata containing the run and suite identity.
        resolved_case: Validated assets matching the source case, if available.

    Returns:
        JSON-compatible scoring metadata. The source sample retains its
        original output and validation. A hard failure yields unusable status.
        Subjective ratings remain empty in offline mode.

    Example:
        >>> score_deterministic({}, {}, None)["unscored_reason"]
        'missing_generated_message'
    """
    record: dict[str, Any] = {
        "scoring_schema_version": SCORING_SCHEMA_VERSION,
        "taxonomy_version": TAXONOMY_VERSION,
        "scoring_mode": "deterministic",
        "scoring_status": "unscored",
        "unscored_reason": None,
        "source": {
            "run_id": run_metadata.get("run_id"),
            "suite_id": run_metadata.get("suite_id"),
            "suite_version": run_metadata.get("suite_version"),
            **{key: sample_metadata.get(key) for key in _SOURCE_SAMPLE_FIELDS},
        },
        "rubric_identity": None,
        "scoring_profile_identity": None,
        "fixture_asset_digest": None,
        "deterministic_checks": [],
        "hard_failure_gates": [],
        "quality_errors": [],
        "operational_errors": [],
        "judge_configuration": None,
        "judge_result": None,
        "judge_operational_error": None,
        "effective_ratings": {
            "accuracy": None,
            "message_quality": None,
            "style_context_fit": None,
            "usability": None,
            "hard_failed": None,
            "derived_from": None,
        },
    }

    message = sample_metadata.get("generated_message")
    if not isinstance(message, str):
        record["unscored_reason"] = (
            "candidate_operational_failure"
            if sample_metadata.get("operational_error")
            else "missing_generated_message"
        )
        return record

    if resolved_case is None:
        record["unscored_reason"] = "case_assets_unavailable"
        return record
    if not _matches_case(sample_metadata, resolved_case):
        record["unscored_reason"] = "incompatible_case_assets"
        return record

    validation = sample_metadata.get("production_validation")
    if (
        not isinstance(validation, Mapping)
        or type(validation.get("valid")) is not bool
        or validation.get("category") == "operational"
    ):
        record["unscored_reason"] = "missing_production_validation"
        return record

    max_chars = sample_metadata.get("max_chars")
    if "max_chars" not in sample_metadata or (
        max_chars is not None and (type(max_chars) is not int or max_chars <= 0)
    ):
        record["unscored_reason"] = "invalid_max_chars"
        return record

    checks, gates = run_deterministic_checks(
        message=message,
        validation=validation,
        max_chars=max_chars,
        case=resolved_case,
    )
    rubric = resolved_case.rubric
    profile = resolved_case.scoring_profile
    record.update(
        scoring_status="scored",
        rubric_identity={
            "id": rubric.id,
            "revision": rubric.revision,
            "digest": stable_asset_digest(rubric),
        },
        scoring_profile_identity={
            "id": profile.id,
            "revision": profile.revision,
            "digest": stable_asset_digest(profile),
        },
        fixture_asset_digest=stable_asset_digest(resolved_case.fixture),
        deterministic_checks=[
            {**asdict(check), "quality_errors": list(check.quality_errors)}
            for check in checks
        ],
        hard_failure_gates=[asdict(gate) for gate in gates],
        quality_errors=sorted(
            {category for check in checks for category in check.quality_errors}
        ),
    )
    record["effective_ratings"].update(
        usability="unusable" if gates else None,
        hard_failed=bool(gates),
        derived_from="deterministic_checks",
    )
    return record


def _judge_failure(
    record: dict[str, Any], reason: str, detail: str | None = None
) -> None:
    operational_error = {"category": reason}
    if detail is not None:
        operational_error["detail"] = detail
    record.update(
        scoring_status="unscored",
        unscored_reason=reason,
        judge_status="failed",
        operational_errors=[reason],
        judge_operational_error=operational_error,
    )


def validate_judge_evidence(
    sample: Mapping[str, object], case: ResolvedCase
) -> JudgeEvidence:
    """Validate saved judge evidence against the selected case.

    Args:
        sample: Saved candidate metadata containing evidence and message format.
        case: Resolved assets used to generate the candidate.

    Returns:
        Validated evidence ready for the judge prompt.

    Raises:
        ValueError: With the unscored reason if evidence is missing or invalid.
    """
    if case.fixture.origin != "synthetic" or JUDGE_EVIDENCE_KEY not in sample:
        raise ValueError("missing_curated_judge_evidence")
    try:
        evidence = JudgeEvidence.model_validate(sample[JUDGE_EVIDENCE_KEY], strict=True)
    except ValidationError as error:
        raise ValueError("invalid_judge_evidence") from error
    if (
        sha256(evidence.staged_diff.encode("utf-8")).hexdigest()
        != case.fixture.expected_staged_diff_sha256
        or sample.get("format") not in case.case.formats
    ):
        raise ValueError("invalid_judge_evidence")
    return evidence


async def score_with_judge(
    record: dict[str, Any],
    sample: dict[str, Any],
    case: ResolvedCase | None,
    configuration: JudgeConfiguration,
) -> None:
    """Judge an eligible sample once and add the validated result to its score.

    Args:
        record: Deterministic score record to update in place.
        sample: Saved candidate metadata, including the generated message and judge evidence.
        case: Resolved assets for the candidate, or None if unavailable.
        configuration: Judge model, timeout, and response token limit.
    """
    from inspect_ai.model import (
        ChatMessageSystem,
        ChatMessageUser,
        GenerateConfig,
    )

    from .judge_provider import get_judge_model

    record.update(
        scoring_mode="judge",
        judge_configuration=configuration.model_dump(mode="json"),
        judge_status="not_eligible",
    )
    if record["scoring_status"] == "unscored" or case is None:
        return
    if record["hard_failure_gates"]:
        record["judge_status"] = "skipped_hard_failure"
        return
    try:
        evidence = validate_judge_evidence(sample, case)
    except ValueError as error:
        _judge_failure(record, str(error))
        return

    prompt = build_judge_prompt(
        evidence,
        case,
        message=sample["generated_message"],
        format_name=sample["format"],
        max_chars=sample["max_chars"],
    )
    try:
        model = get_judge_model(configuration.model)
        record["judge_requested"] = True
        output = await model.generate(
            [
                ChatMessageSystem(content=prompt.system),
                ChatMessageUser(content=prompt.user),
            ],
            config=GenerateConfig(
                max_retries=0,
                timeout=configuration.timeout,
                max_tokens=configuration.max_tokens,
            ),
        )
    except Exception as error:
        failure = classify_error(error)
        _judge_failure(record, failure.category, failure.message)
        return
    stop_detail = (
        "The judge reached its response token limit."
        if output.stop_reason == "max_tokens"
        else None
    )
    if not output.completion.strip():
        _judge_failure(record, "empty_response", stop_detail)
        return
    try:
        result = parse_judge_response(
            output.completion, style_context_applicable=prompt.style_context_applicable
        )
    except JudgeResponseError as error:
        detail = f"{stop_detail}\n{error}" if stop_detail else str(error)
        _judge_failure(record, "judge_parse_error", detail)
        return
    record["hard_failure_gates"].extend(
        {
            "gate": finding,
            "source": "judge_result",
            "evidence": "The rubric judge identified this hard failure.",
        }
        for finding in result.hard_failure_findings
    )
    hard_failed = bool(record["hard_failure_gates"])
    record.update(
        judge_status="completed",
        judge_result=result.model_dump(mode="json"),
        quality_errors=sorted(
            set(record["quality_errors"]) | set(result.quality_errors)
        ),
        effective_ratings={
            **result.scores.model_dump(),
            "usability": "unusable" if hard_failed else result.usability,
            "hard_failed": hard_failed,
            "derived_from": "judge_result",
        },
    )
