"""Score saved gmuse candidates using Inspect’s native workflow."""

from __future__ import annotations

import os
import asyncio
from hashlib import sha256
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from .errors import SHARED_FAILURES, failure_guidance
from .preflight import PreflightError, check_model, check_directory
from .judge import JudgeConfiguration
from .logs import EVAL_SCHEMA_VERSION
from .results import ResolvedCase
from .scoring import score_deterministic, score_with_judge
from .validate import validate_suite

if TYPE_CHECKING:
    from inspect_ai.log import EvalLog
    from inspect_ai.scorer import Score

DETERMINISTIC_SCORER_NAME = "gmuse_deterministic"
JUDGE_SCORER_NAME = "gmuse_judge"
OUTCOME_SCORER_NAME = "gmuse_scoring_outcome"
_UNSCORED_DETAILS = {
    "candidate_operational_failure": "Candidate generation failed. See its sample metadata.",
    "missing_generated_message": "The candidate log has no generated message.",
    "case_assets_unavailable": "The case assets used for generation are unavailable.",
    "incompatible_case_assets": "The saved case identities differ from the current assets.",
    "missing_production_validation": "The saved production validation is unavailable or invalid.",
    "invalid_max_chars": "The saved character limit is missing or invalid.",
    "missing_curated_judge_evidence": "Curated judge evidence is missing from this sample.",
    "invalid_judge_evidence": "The saved judge evidence failed validation.",
    "empty_response": "The judge returned no response text.",
    "judge_parse_error": "The judge response failed rubric validation. See the judge call in the transcript.",
}


class InspectScoringError(ValueError):
    """A saved Inspect run or output location cannot be used for scoring."""


class InspectScoringExecutionError(InspectScoringError):
    """Scoring started but the framework or output publication failed."""


@dataclass(frozen=True, slots=True)
class InspectScoringSummary:
    """Scoring counts and the path of the written Inspect log."""

    total: int
    scored: int
    unscored: int
    hard_failed: int
    destination: Path
    judge_requests: int = 0
    rubric_judgments: int = 0
    unscored_samples: tuple[tuple[str, str, str | None], ...] = ()


def _paths(source: Path, destination: Path) -> tuple[Path, Path]:
    try:
        source = source.expanduser().resolve()
        destination = destination.expanduser().absolute()
        resolved_destination = destination.resolve()
    except (OSError, RuntimeError) as error:
        raise InspectScoringError("Cannot resolve the Inspect log paths.") from error
    if source == resolved_destination:
        raise InspectScoringError("Choose a different path for the scored log.")
    if destination.suffix != ".eval":
        raise InspectScoringError("The scored log path must end in .eval.")
    if destination.exists() or destination.is_symlink():
        raise InspectScoringError("The scored log already exists.")
    if not source.is_file():
        raise InspectScoringError("The source Inspect log must be a local file.")
    return source, destination


def _candidate_log(
    source: Path,
    evals_dir: Path,
) -> tuple[EvalLog, dict[str, ResolvedCase]]:
    from inspect_ai.log import read_eval_log

    try:
        with source.open("rb") as stream:
            log = read_eval_log(stream)
    except Exception as error:
        raise InspectScoringError("Cannot read the requested Inspect log.") from error
    run_metadata = log.metadata or {}
    if run_metadata.get("gmuse_eval_schema_version") != EVAL_SCHEMA_VERSION:
        raise InspectScoringError(
            "Unsupported gmuse runner log schema. Rerun the eval with the current runner."
        )
    if not log.samples:
        raise InspectScoringError("The Inspect log has no original candidate samples.")
    if (
        "scoring" in run_metadata
        or log.eval.model_roles
        or any(sample.scores for sample in log.samples)
    ):
        raise InspectScoringError("Provide an original gmuse candidate runner log.")
    suite_id = run_metadata.get("suite_id")
    if not isinstance(suite_id, str) or not suite_id:
        raise InspectScoringError("The runner log is missing its suite identity.")
    if not isinstance(run_metadata.get("run_id"), str) or not run_metadata["run_id"]:
        raise InspectScoringError("The runner log is missing its run identity.")
    try:
        validated = validate_suite(evals_dir, suite_id)
    except (OSError, ValueError) as error:
        raise InspectScoringError("Cannot load the runner log's eval suite.") from error
    if validated.suite is None or validated.report.status != "passed":
        raise InspectScoringError("The runner log's eval suite did not validate.")
    if run_metadata.get("suite_version") != str(validated.suite.revision):
        raise InspectScoringError(
            "The eval suite revision differs from the runner log."
        )
    identities = {(sample.id, sample.epoch) for sample in log.samples}
    if len(identities) != len(log.samples):
        raise InspectScoringError(
            "The candidate log contains duplicate sample identities."
        )
    return log, {case.case.id: case for case in validated.resolved_cases}


@contextmanager
def _reserve_destination(destination: Path) -> Iterator[None]:
    lock = destination.with_name(f".{destination.name}.lock")
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        descriptor = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError as error:
        raise InspectScoringError(
            "The scored log path is reserved by another execution."
        ) from error
    except OSError as error:
        raise InspectScoringError(
            "Cannot reserve the scored Inspect log path."
        ) from error
    os.close(descriptor)
    try:
        if destination.exists() or destination.is_symlink():
            raise InspectScoringError("The scored log already exists.")
        yield
    finally:
        lock.unlink(missing_ok=True)


def _native_score(record: dict[str, Any], answer: str | None) -> Score:
    from inspect_ai.scorer import Score

    from .inspect_metrics import RUBRIC_DIMENSIONS

    explanation = []
    reason = record["unscored_reason"]
    if reason is not None:
        description = _UNSCORED_DETAILS.get(reason, "The judge request failed.")
        explanation.append(f"**Unscored ({reason})** — {description}")
        if detail := (record["judge_operational_error"] or {}).get("detail"):
            explanation.extend(f"- {line}" for line in detail.splitlines())

    ratings = record["effective_ratings"]
    value = {key: ratings[key] for key in RUBRIC_DIMENSIONS if ratings[key] is not None}
    value["hard_checks_passed"] = not ratings["hard_failed"]
    if ratings["usability"] is not None:
        value["usability"] = ratings["usability"]
    if judge_result := record["judge_result"]:
        rationales = judge_result["rationales"]
        explanation.append("**Rubric judgment**")
        for key in RUBRIC_DIMENSIONS:
            label = key.replace("_", " ").capitalize()
            if ratings[key] is None:
                explanation.append(f"- {label} — not applicable")
            else:
                explanation.append(f"- {label} ({ratings[key]}/4) — {rationales[key]}")
        judge_usability = judge_result["usability"]
        explanation.append(
            f"- Usability ({judge_usability}) — {rationales['usability']}"
        )
        if judge_usability != ratings["usability"]:
            explanation.append(
                "Effective usability is unusable because the judge identified a hard failure."
            )
    elif record.get("judge_status") == "skipped_hard_failure":
        explanation.append(
            "The deterministic hard failure made the candidate unusable. No judge call was made."
        )

    if gates := record["hard_failure_gates"]:
        explanation.append("**Hard failures**")
        explanation.extend(f"- {gate['gate']} — {gate['evidence']}" for gate in gates)
    if errors := record["quality_errors"]:
        explanation.append(f"**Quality errors** — {', '.join(errors)}")
    if checks := record["deterministic_checks"]:
        explanation.append("**Deterministic checks**")
        explanation.extend(
            f"- {check['check_id']} ({check['status']}) — {check['evidence']}"
            for check in checks
        )
    details = "\n".join(
        f"\n{line}" if index and not line.startswith("- ") else line
        for index, line in enumerate(explanation)
    )
    if reason is not None:
        return Score.unscored(
            reason=reason, answer=answer, explanation=details, metadata=record
        )
    return Score(value=value, answer=answer, explanation=details, metadata=record)


def _attach_scores(
    log: EvalLog,
    cases: dict[str, ResolvedCase],
    name: str,
    judge: JudgeConfiguration | None,
) -> EvalLog:
    from inspect_ai import score
    from inspect_ai.log import HeadlineMetric
    from inspect_ai.scorer import Score, Scorer, Target, scorer
    from inspect_ai.solver import TaskState
    from inspect_ai.viewer import TaskSamplesColumn, TaskSamplesView, ViewerConfig

    from .inspect_metrics import (
        HARD_FAILURE,
        RUBRIC_DIMENSIONS,
        UNSCORED,
        results_metric,
        unscored_or_hard_failed,
    )

    run_metadata = log.metadata or {}
    blocked: str | None = None
    judge_lock = asyncio.Lock()

    @scorer(metrics=[results_metric(judge is not None)], name=name)
    def gmuse_score() -> Scorer:
        async def score_sample(state: TaskState, target: Target) -> Score:
            nonlocal blocked
            sample = state.metadata
            case_id = sample.get("case_id")
            case = cases.get(case_id) if isinstance(case_id, str) else None
            record = score_deterministic(sample, run_metadata, case)
            if judge is not None:
                async with judge_lock:
                    if blocked is None:
                        await score_with_judge(record, sample, case, judge)
                        if record.get("unscored_reason") in SHARED_FAILURES:
                            blocked = record["unscored_reason"]
                    elif (
                        record["scoring_status"] != "unscored"
                        and not record["hard_failure_gates"]
                    ):
                        from .scoring import _judge_failure

                        record.update(
                            scoring_mode="judge",
                            judge_configuration=judge.model_dump(mode="json"),
                        )
                        _judge_failure(
                            record,
                            blocked,
                            "Skipped after a shared judge failure. "
                            + failure_guidance(blocked),
                        )
            message = sample.get("generated_message")
            return _native_score(record, message if isinstance(message, str) else None)

        return score_sample

    @scorer(metrics=[unscored_or_hard_failed()], name=OUTCOME_SCORER_NAME)
    def scoring_outcome() -> Scorer:
        async def outcome(state: TaskState, target: Target) -> Score:
            assert state.scores is not None
            result = state.scores[name]
            record = result.metadata or {}
            if record.get("scoring_status") == "unscored":
                value = UNSCORED
            elif record.get("hard_failure_gates"):
                value = HARD_FAILURE
            elif record.get("judge_status") == "completed":
                value = "Judged"
            else:
                value = "Checks passed"
            # The viewer takes Answer from the headline scorer when one is set.
            return Score(value=value, answer=result.answer)

        return outcome

    try:
        log.eval.headline_metric = HeadlineMetric(
            scorer=OUTCOME_SCORER_NAME, metric="unscored_or_hard_failed"
        )
        columns = (*RUBRIC_DIMENSIONS, "usability") if judge else ("usability",)
        samples_view = TaskSamplesView(
            name="gmuse scoring",
            columns=[
                TaskSamplesColumn(id="sampleId"),
                TaskSamplesColumn(id="answer"),
                TaskSamplesColumn.score(OUTCOME_SCORER_NAME),
                *(TaskSamplesColumn.score(name, key) for key in columns),
                TaskSamplesColumn(id="tokens"),
                TaskSamplesColumn(id="input", visible=False),
                TaskSamplesColumn(id="target", visible=False),
                TaskSamplesColumn(id="duration", visible=False),
                TaskSamplesColumn.score(name, "hard_checks_passed", visible=False),
            ],
            score_labels={OUTCOME_SCORER_NAME: "Scoring outcome"},
        )
        log.eval.viewer = (log.eval.viewer or ViewerConfig()).model_copy(
            update={"task_samples_view": samples_view}
        )
        return score(
            log,
            [gmuse_score(), scoring_outcome()],
            model="mockllm/deterministic",
            action="overwrite",
            display="none",
            copy=False,
        )
    except Exception as error:
        raise InspectScoringExecutionError(
            "Could not score the recorded candidate samples. Check Inspect and output permissions."
        ) from error


def _add_judge_usage(log: EvalLog, judge: JudgeConfiguration) -> None:
    from inspect_ai.event import ModelEvent

    from .inspect_usage import add_usage

    # Post-hoc scoring adds model events but does not update the usage totals.
    for sample in log.samples or []:
        for event in sample.events:
            if (
                isinstance(event, ModelEvent)
                and event.model == f"gmuse-litellm/{judge.model}"
                and (usage := event.output.usage) is not None
            ):
                add_usage(sample.model_usage, judge.model, usage)
                add_usage(sample.role_usage, "judge", usage)
                add_usage(log.stats.model_usage, judge.model, usage)
                add_usage(log.stats.role_usage, "judge", usage)


def _latest_timestamp(previous: str | None) -> str:
    """Return the later of now and a saved ISO timestamp, normalized to UTC."""
    now = datetime.now(timezone.utc)
    if not previous:
        return now.isoformat()
    try:
        saved = datetime.fromisoformat(previous)
    except ValueError as error:
        raise InspectScoringError(
            "The saved log timestamp is invalid. Regenerate the candidate log."
        ) from error
    # Legacy timestamps without an offset are interpreted as UTC, independently
    # of the machine's local timezone.
    if saved.tzinfo is None:
        saved = saved.replace(tzinfo=timezone.utc)
    return max(now, saved.astimezone(timezone.utc)).isoformat()


def _mark_scored_log(
    log: EvalLog, source: Path, judge: JudgeConfiguration | None, started_at: str
) -> None:
    metadata = log.eval.metadata or {}
    stage = "judged" if judge is not None else "checked"
    log.eval.metadata = {
        **metadata,
        "scoring": {
            "mode": "judge" if judge is not None else "deterministic",
            "judge_configuration": judge.model_dump(mode="json")
            if judge is not None
            else None,
            "candidate_log": {
                "file": source.name,
                "gmuse_run_id": metadata.get("run_id"),
                "eval_id": log.eval.eval_id,
                "run_id": log.eval.run_id,
                "task_id": log.eval.task_id,
                "task": log.eval.task,
                "status": log.status,
                "created": log.eval.created,
                "started_at": log.stats.started_at,
                "completed_at": log.stats.completed_at,
            },
        },
    }
    log.eval.task = f"{log.eval.task.removesuffix('-candidates')}-{stage}"
    log.eval.task_display_name = log.eval.task
    log.eval.task_description = (
        f"Rubric judging with {judge.model} and deterministic checks on {source.name}."
        if judge is not None
        else f"Deterministic checks on {source.name}."
    )
    log.eval.eval_id = uuid4().hex
    log.eval.run_id = uuid4().hex
    log.eval.task_id = uuid4().hex
    log.eval.created = started_at
    log.stats.started_at = started_at
    log.stats.completed_at = _latest_timestamp(started_at)


def _publish(log: EvalLog, destination: Path) -> None:
    from inspect_ai.log import write_eval_log

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=destination.parent) as directory:
            temporary_log = Path(directory) / destination.name
            write_eval_log(log, temporary_log, format="eval")
            destination.hardlink_to(temporary_log)
    except FileExistsError as error:
        raise InspectScoringError("The scored log already exists.") from error
    except Exception as error:
        raise InspectScoringExecutionError(
            "Cannot write the scored Inspect log."
        ) from error


def _summary(
    log: EvalLog, scorer_name: str, destination: Path
) -> InspectScoringSummary:
    records = [
        (str(sample.id), sample.scores[scorer_name].metadata or {})
        for sample in log.samples or []
        if sample.scores and scorer_name in sample.scores
    ]
    scored = sum(record["scoring_status"] == "scored" for _, record in records)
    return InspectScoringSummary(
        total=len(log.samples or []),
        scored=scored,
        unscored=len(log.samples or []) - scored,
        hard_failed=sum(bool(record["hard_failure_gates"]) for _, record in records),
        destination=destination,
        judge_requests=sum(
            record.get("judge_requested") is True for _, record in records
        ),
        rubric_judgments=sum(
            record.get("judge_status") == "completed" for _, record in records
        ),
        unscored_samples=tuple(
            (
                sample_id,
                record["unscored_reason"],
                (record["judge_operational_error"] or {}).get("detail"),
            )
            for sample_id, record in records
            if record["unscored_reason"] is not None
        ),
    )


def _preflight_samples(
    log: EvalLog, cases: dict[str, ResolvedCase], judge: JudgeConfiguration | None
) -> None:
    """Reject locally verifiable asset and evidence failures before scoring."""
    from .scoring_evidence import JUDGE_EVIDENCE_KEY, JudgeEvidence

    for sample in log.samples or []:
        metadata = sample.metadata or {}
        record = score_deterministic(
            metadata,
            log.metadata or {},
            cases.get(str(metadata.get("case_id", ""))),
        )
        if record["unscored_reason"] in {
            "case_assets_unavailable",
            "incompatible_case_assets",
            "missing_production_validation",
            "invalid_max_chars",
        }:
            raise InspectScoringError(
                "Candidate assets or metadata are incompatible. Regenerate candidates with the current assets."
            )
        if (
            judge is not None
            and record["scoring_status"] == "scored"
            and not record["hard_failure_gates"]
        ):
            try:
                evidence = JudgeEvidence.model_validate(
                    metadata.get(JUDGE_EVIDENCE_KEY), strict=True
                )
                case = cases[str(metadata["case_id"])]
                if (
                    sha256(evidence.staged_diff.encode("utf-8")).hexdigest()
                    != case.fixture.expected_staged_diff_sha256
                    or metadata.get("format") not in case.case.formats
                ):
                    raise ValueError(
                        "Judge evidence differs from the selected fixture."
                    )
            except ValueError as error:
                raise InspectScoringError(
                    "Invalid judge evidence. Regenerate candidates with the current runner."
                ) from error


def score_inspect_log(
    source: Path,
    destination: Path,
    *,
    evals_dir: Path = Path("evals"),
    judge: JudgeConfiguration | None = None,
    max_samples: int | None = None,
) -> InspectScoringSummary:
    """Score saved candidate outputs, optionally using a curated-fixture judge.

    Args:
        source: An original gmuse candidate log on the local filesystem.
        destination: A new, distinct path ending in ``.eval``.
        evals_dir: Directory containing the suite and case assets.
        judge: Explicit model and settings for optional live judging.
        max_samples: Maximum selected samples for a live judging run.

    Returns:
        Scoring counts and the path of the new Inspect log.

    Raises:
        InspectScoringError: If the source or its suite cannot be used, or
            the destination cannot be reserved or written.
    """
    source, destination = _paths(source, destination)
    log, cases = _candidate_log(source, evals_dir)
    name = DETERMINISTIC_SCORER_NAME
    if judge is not None:
        if max_samples is None or max_samples < 1:
            raise InspectScoringError(
                "Live judging requires a positive --limit-samples."
            )
        selected = len(log.samples or [])
        if selected > max_samples:
            raise InspectScoringError(
                f"Selected samples {selected} exceed --limit-samples {max_samples}."
            )
        if (log.metadata or {}).get("judge_evidence_captured") is not True:
            raise InspectScoringError(
                "Live judging requires a log from a live run of synthetic fixtures "
                "with hints and repository instructions from the eval assets. "
                "This log can be scored offline."
            )
        try:
            check_model(judge.model, judge.timeout)
        except PreflightError as error:
            raise InspectScoringError(str(error)) from error
        name = JUDGE_SCORER_NAME
    _preflight_samples(log, cases, judge)
    try:
        check_directory(destination.parent)
    except PreflightError as error:
        raise InspectScoringError(str(error)) from error
    # Validate and compare saved times before execution, including when the
    # source uses a different UTC offset or the system clock has moved back.
    started_at = _latest_timestamp(log.stats.completed_at)
    with _reserve_destination(destination):
        try:
            scored = _attach_scores(log, cases, name, judge)
        except InspectScoringExecutionError:
            # Native scoring mutates this log. Preserve any attached scores if
            # framework execution fails after some samples completed.
            _mark_scored_log(log, source, judge, started_at)
            _publish(log, destination)
            raise
        if judge is not None:
            _add_judge_usage(scored, judge)
        from inspect_ai.log import EvalError

        for sample in scored.samples or []:
            record = (
                (sample.scores[name].metadata or {})
                if sample.scores and name in sample.scores
                else {}
            )
            if failure := record.get("judge_operational_error"):
                category = failure["category"]
                # Native viewer Errors remain visible alongside unscored rubric records.
                message = failure_guidance(category)
                sample.error = EvalError(
                    message=message, traceback=message, traceback_ansi=message
                )
        _mark_scored_log(scored, source, judge, started_at)
        _publish(scored, destination)
    return _summary(scored, name, destination)
