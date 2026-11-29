"""Score saved gmuse candidates using Inspect’s native workflow."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING

from .judge import JudgeConfiguration
from .logs import EVAL_SCHEMA_VERSION
from .results import ResolvedCase
from .scoring import score_deterministic, score_with_judge
from .validate import validate_suite

if TYPE_CHECKING:
    from inspect_ai.log import EvalLog

DETERMINISTIC_SCORER_NAME = "gmuse_deterministic"
JUDGE_SCORER_NAME = "gmuse_judge"


class InspectScoringError(ValueError):
    """A saved Inspect run or output location cannot be used for scoring."""


@dataclass(frozen=True, slots=True)
class InspectScoringSummary:
    """Scoring counts and the path of the written Inspect log."""

    total: int
    scored: int
    unscored: int
    hard_failed: int
    destination: Path
    judge_requests: int = 0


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
    if log.eval.model_roles or any(
        {DETERMINISTIC_SCORER_NAME, JUDGE_SCORER_NAME}.intersection(sample.scores or {})
        for sample in log.samples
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


def _attach_scores(
    log: EvalLog,
    cases: dict[str, ResolvedCase],
    name: str,
    judge: JudgeConfiguration | None,
) -> EvalLog:
    from inspect_ai import score
    from inspect_ai.scorer import Score, Scorer, Target, scorer
    from inspect_ai.solver import TaskState

    run_metadata = log.metadata or {}

    @scorer(metrics=[], name=name)
    def gmuse_score() -> Scorer:
        async def score_sample(state: TaskState, target: Target) -> Score:
            sample = state.metadata
            case_id = sample.get("case_id")
            case = cases.get(case_id) if isinstance(case_id, str) else None
            record = score_deterministic(sample, run_metadata, case)
            if judge is not None:
                await score_with_judge(record, sample, case, judge)
                if record["scoring_status"] == "unscored":
                    return Score.unscored(
                        reason=record["unscored_reason"], metadata=record
                    )
            return Score(value=record["scoring_status"], metadata=record)

        return score_sample

    try:
        return score(log, gmuse_score(), model="mockllm/deterministic", display="none")
    except Exception as error:
        raise InspectScoringError(
            "Could not score the recorded candidate samples."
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
        raise InspectScoringError("Cannot write the scored Inspect log.") from error


def _summary(
    log: EvalLog, scorer_name: str, destination: Path
) -> InspectScoringSummary:
    records = [
        sample.scores[scorer_name].metadata or {}
        for sample in log.samples or []
        if sample.scores and scorer_name in sample.scores
    ]
    scored = sum(record["scoring_status"] == "scored" for record in records)
    return InspectScoringSummary(
        total=len(log.samples or []),
        scored=scored,
        unscored=len(log.samples or []) - scored,
        hard_failed=sum(bool(record["hard_failure_gates"]) for record in records),
        destination=destination,
        judge_requests=sum(record.get("judge_requested") is True for record in records),
    )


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
        name = JUDGE_SCORER_NAME
    with _reserve_destination(destination):
        scored = _attach_scores(log, cases, name, judge)
        if judge is not None:
            _add_judge_usage(scored, judge)
        _publish(scored, destination)
    return _summary(scored, name, destination)
