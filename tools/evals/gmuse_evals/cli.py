"""Typer presentation layer for maintainer eval validation."""

from __future__ import annotations

import subprocess
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path
from shlex import quote

import typer
from pydantic import ValidationError

from . import presentation as ui
from .inspect_runner import run_inspect_plan
from .inspect_scorers import InspectScoringError, score_inspect_log
from .preflight import PreflightError
from .judge import JudgeConfiguration
from .load import EvalLoadError
from .logs import summarize_results
from .models import SuiteComposition, ValidationIssue
from .run_plan import RunPlanError, build_run_plan
from .validate import validate_suite

DEFAULT_LIVE_SAMPLE_LIMIT = 10

app = typer.Typer(
    add_completion=False,
    no_args_is_help=True,
    help="Validate, run, and score maintainer gmuse evaluations.",
)
validate_app = typer.Typer(add_completion=False, help="Validate an eval suite.")
app.add_typer(validate_app, name="validate")


def _warn_on_unpinned_inputs(evals_dir: Path) -> None:
    """Warn when HEAD may not identify the runner and eval assets on disk."""
    try:
        root = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
        checkout = Path(root.stdout.strip()).resolve()
        assets = evals_dir.resolve()
        if not assets.is_relative_to(checkout):
            ui.line(
                "Warning: eval assets are outside the checkout. The project revision "
                "does not identify those assets.",
                err=True,
            )
            return
        status = subprocess.run(
            [
                "git",
                "status",
                "--porcelain",
                "--untracked-files=all",
                "--",
                str(assets.relative_to(checkout)),
                "src/gmuse",
                "tools/evals",
                "pyproject.toml",
                "uv.lock",
            ],
            cwd=checkout,
            check=True,
            capture_output=True,
            text=True,
            timeout=5,
        )
    except (OSError, subprocess.SubprocessError):
        ui.line("Warning: could not verify eval checkout provenance.", err=True)
        return
    if status.stdout:
        ui.line(
            "Warning: Local eval changes are not captured by the recorded revision.",
            err=True,
        )


def _render_issues(title: str, issues: Sequence[ValidationIssue]) -> None:
    """Render issue objects without coupling validation to Typer."""
    if not issues:
        return
    grouped: dict[tuple[str, str], list[str]] = defaultdict(list)
    for issue in issues:
        grouped[(issue.code, issue.message)].append(
            issue.asset_id or issue.path or "suite"
        )
    for (_, message), identifiers in grouped.items():
        ui.issue(message, identifiers, warning=title == "Warnings")


def _render_composition(composition: SuiteComposition) -> None:
    """Render counted composition without exposing raw asset metadata."""
    if not composition.groups:
        return
    ui.line("Suite composition")
    for group in composition.groups:
        ui.line(f"\n{group.name}")
        for entry in group.entries:
            suffix = "case" if entry.case_count == 1 else "cases"
            ui.line(f"- {entry.label}: {entry.case_count} {suffix}")


@validate_app.callback(invoke_without_command=True)
def validate(
    suite: str = typer.Option("smoke", "--suite", help="Suite identifier to validate."),
    evals_dir: Path = typer.Option(
        Path("evals"), "--evals-dir", help="Root directory containing eval assets."
    ),
    strict_composition: bool = typer.Option(
        False,
        "--strict-composition",
        help="Promote advisory composition-goal shortfalls to failures.",
    ),
) -> None:
    """Validate a suite without model, judge, or network calls.

    The callback stays presentation-only so later runners can call the same
    structured validator directly.

    Args:
        suite: Stable suite identifier.
        evals_dir: Root directory containing eval assets.
        strict_composition: Whether advisory composition-goal shortfalls fail.

    Raises:
        typer.Exit: With status one when loading or validation fails.

    Example:
        Run ``python -m tools.evals.gmuse_evals validate --suite smoke``.
    """
    try:
        result = validate_suite(
            evals_dir,
            suite,
            strict_composition=strict_composition,
        )
    except EvalLoadError as error:
        ui.context("validate", [("Suite", suite), ("Mode", "offline")])
        ui.failure(str(error))
        raise typer.Exit(code=1) from error

    report = result.report
    ui.context("validate", [("Suite", report.suite_id), ("Mode", "offline")])
    ui.status(report.status)
    if report.status == "failed":
        ui.line()
        _render_issues("Errors", report.errors)
    _render_issues("Warnings", report.warnings)
    ui.counts(
        [
            ("Cases", len(result.resolved_cases)),
            ("Fixtures", len({item.fixture.id for item in result.resolved_cases})),
            ("Warnings", len(report.warnings)),
        ]
    )
    if report.composition_goals:
        ui.line("\nComposition goals:")
        for goal in report.composition_goals:
            ui.line(
                f"- {goal.selector}={goal.value}: observed {goal.observed_cases}, "
                f"required {goal.minimum_cases} ({goal.severity}) - {goal.status}"
            )
    ui.line()
    _render_composition(report.composition)
    if report.status == "failed":
        raise typer.Exit(code=1)


@app.command("run")
def run(
    mode: str = typer.Option(
        ..., "--mode", help="Execution mode: check (offline) or live (provider calls)."
    ),
    suite: str = typer.Option("smoke", "--suite", help="Validated suite identifier."),
    evals_dir: Path = typer.Option(
        Path("evals"), "--evals-dir", help="Root directory containing eval assets."
    ),
    model: list[str] = typer.Option(
        [], "--model", help="Live model identifier; repeat for a model matrix."
    ),
    format: str | None = typer.Option(None, "--format", help="Format override."),
    history_depth: int | None = typer.Option(None, "--history-depth"),
    include_branch: bool | None = typer.Option(
        None, "--include-branch/--no-include-branch"
    ),
    hint: str | None = typer.Option(None, "--hint"),
    repository_instructions: Path | None = typer.Option(
        None, "--repository-instructions"
    ),
    max_chars: int | None = typer.Option(None, "--max-chars"),
    temperature: float | None = typer.Option(None, "--temperature"),
    max_tokens: int | None = typer.Option(None, "--max-tokens"),
    limit_samples: int | None = typer.Option(
        None,
        "--limit-samples",
        min=1,
        help=f"Maximum selected samples (live default: {DEFAULT_LIVE_SAMPLE_LIMIT}).",
    ),
    log_dir: Path | None = typer.Option(None, "--log-dir"),
    preserve_debug: bool = typer.Option(False, "--preserve-debug"),
    strict_composition: bool = typer.Option(False, "--strict-composition"),
) -> None:
    """Run a validated suite through the production-path Inspect runner.

    Args:
        mode: Execution mode, either offline check or live generation.
        suite: ID of the suite to run.
        evals_dir: Directory containing eval assets.
        model: Candidate model IDs for live generation.
        format: Optional commit message format override.
        history_depth: Optional limit on recent commits included in the prompt.
        include_branch: Optional override for including branch context.
        hint: Optional hint to include in the generation prompt.
        repository_instructions: Optional path to instructions for candidate generation.
        max_chars: Optional maximum commit message length.
        temperature: Optional sampling temperature override.
        max_tokens: Optional maximum tokens per generation response.
        limit_samples: Sample cap override. Live execution defaults to ten.
        log_dir: Optional destination directory for Inspect logs.
        preserve_debug: Whether to save temporary repositories and raw prompts.
        strict_composition: Whether to treat advisory composition shortfalls as errors.

    Raises:
        typer.Exit: If validation or execution fails.

    Example:
        Run ``python -m tools.evals.gmuse_evals run --mode check --suite smoke``.
    """
    if mode not in {"check", "live"}:
        ui.failure("--mode must be one of: check, live.", phase="preflight failed")
        raise typer.Exit(code=2)
    if repository_instructions is not None:
        try:
            instructions = repository_instructions.read_text(encoding="utf-8")
        except OSError as error:
            ui.failure(
                f"cannot read repository instructions: {error}",
                phase="preflight failed",
            )
            raise typer.Exit(code=2) from error
    else:
        instructions = None
    overrides = {
        key: value
        for key, value in {
            "format": format,
            "history_depth": history_depth,
            "include_branch": include_branch,
            "hint": hint,
            "repository_instructions": instructions,
            "max_chars": max_chars,
            "temperature": temperature,
            "max_tokens": max_tokens,
        }.items()
        if value is not None
    }
    if mode == "live" and limit_samples is None:
        limit_samples = DEFAULT_LIVE_SAMPLE_LIMIT
    try:
        validated = validate_suite(
            evals_dir,
            suite,
            strict_composition=strict_composition,
        )
        plan = build_run_plan(
            validated,
            mode=mode,  # type: ignore[arg-type]
            models=tuple(model),
            formats=(format,) if format else (),
            overrides=overrides,
            max_samples=limit_samples,
        )
    except (EvalLoadError, RunPlanError) as error:
        ui.failure(str(error), phase="preflight failed")
        raise typer.Exit(code=2) from error

    ui.context(
        "run",
        [
            ("Suite", plan.suite_id),
            ("Mode", mode),
            ("Models", ", ".join(plan.models) or "deterministic check"),
            ("Selected entries", str(len(plan.entries))),
        ],
    )
    ui.line()
    _warn_on_unpinned_inputs(evals_dir)
    if plan.capture_judge_evidence:
        ui.line("Judge evidence: synthetic diffs and context will be saved in the log")
    elif mode == "live":
        ui.line(
            "Judge evidence unavailable: live scoring requires synthetic fixtures "
            "and any hints or repository instructions to come from the eval assets."
        )
    if not plan.models:
        ui.line("Provider calls: 0")

    try:
        execution = run_inspect_plan(
            plan, log_dir=log_dir, preserve_debug=preserve_debug
        )
    except (PreflightError, ImportError) as error:
        ui.failure(str(error), phase="preflight failed")
        raise typer.Exit(code=1) from error
    except (OSError, RuntimeError, ValueError) as error:
        ui.failure(
            "Execution failed. Check output permissions and Inspect logs for partial results."
        )
        ui.literal(f"Inspect log directory: {log_dir or '.gmuse-evals/inspect'}")
        raise typer.Exit(code=1) from error
    locations = tuple(
        str(getattr(log, "location", ""))
        for log in execution.logs
        if getattr(log, "location", "")
    ) or (str(execution.log_dir),)
    summary = summarize_results(
        list(execution.results),
        planned_entries=len(plan.entries),
        log_locations=locations,
    )
    incomplete = summary.completed_entries < len(plan.entries) or any(
        getattr(log, "status", "success") != "success" for log in execution.logs
    )
    if summary.operational_errors and not (
        summary.validation_passed + summary.validation_failed
    ):
        outcome = "operationally failed"
    elif incomplete or summary.operational_errors:
        outcome = "partially completed"
    elif summary.validation_failed:
        outcome = "quality failed"
    else:
        outcome = "completed"
    ui.status(outcome)
    ui.counts(
        [
            (
                "Completed entries",
                summary.completed_entries - summary.operational_errors,
            ),
            ("Operational errors", summary.operational_errors),
            ("Skipped", max(0, len(plan.entries) - summary.completed_entries)),
            ("Validation passed", summary.validation_passed),
            ("Validation failed", summary.validation_failed),
        ],
        caption="Validation failures describe candidate quality; skipped entries have no result.",
    )
    ui.diagnostics(
        (
            (
                str(error.get("category", "unknown")),
                str(item.get("candidate_model") or "deterministic-check"),
            )
            for item in execution.results
            if isinstance(error := item.get("operational_error"), dict)
        ),
        unit="entries",
    )
    if incomplete:
        ui.line(
            "Warning: Inspect did not finish successfully. Review the logs for partial results before retrying."
        )
    if summary.validation_failed:
        ui.line("Error: Review failed validation checks in the candidate log.")
    ui.heading("Logs")
    for location in locations:
        ui.artifact("Candidate Inspect log", location)
    ui.artifact(
        "View candidates",
        f"uv run inspect view --log-dir {quote(str(execution.log_dir))}",
    )

    if (
        summary.operational_errors
        or summary.completed_entries < len(plan.entries)
        or any(getattr(log, "status", "success") != "success" for log in execution.logs)
    ):
        raise typer.Exit(code=1)
    if summary.validation_failed:
        raise typer.Exit(code=3)


@app.command("score")
def score(
    log: Path = typer.Option(..., "--log", help="Source candidate Inspect log."),
    output: Path = typer.Option(..., "--output", help="New scored .eval file."),
    evals_dir: Path = typer.Option(
        Path("evals"), "--evals-dir", help="Root directory containing eval assets."
    ),
    judge_model: str | None = typer.Option(
        None,
        "--judge-model",
        help="Opt in to live scoring with a LiteLLM model name.",
    ),
    limit_samples: int | None = typer.Option(
        None,
        "--limit-samples",
        min=1,
        help=f"Maximum samples for live judging (default: {DEFAULT_LIVE_SAMPLE_LIMIT}).",
    ),
) -> None:
    """Score saved candidates offline or with an explicitly selected judge.

    Args:
        log: Path to the saved candidate Inspect log.
        output: Path for the new scored Inspect log.
        evals_dir: Directory containing eval assets.
        judge_model: Optional LiteLLM model ID that opts in to rubric judging.
        limit_samples: Sample cap override. Live execution defaults to ten.

    Example:
        Run ``python -m tools.evals.gmuse_evals score --log run.eval --output scored.eval``.
    """
    if judge_model is None and limit_samples is not None:
        raise typer.BadParameter(
            "Only used with --judge-model.", param_hint="--limit-samples"
        )
    try:
        judge = (
            JudgeConfiguration(model=judge_model) if judge_model is not None else None
        )
    except ValidationError as error:
        raise typer.BadParameter(
            "Choose a LiteLLM model name.", param_hint="--judge-model"
        ) from error
    if judge is not None and limit_samples is None:
        limit_samples = DEFAULT_LIVE_SAMPLE_LIMIT
    try:
        summary = score_inspect_log(
            log, output, evals_dir=evals_dir, judge=judge, max_samples=limit_samples
        )
    except (InspectScoringError, ImportError) as error:
        message = (
            "Install the development dependencies to score Inspect logs."
            if isinstance(error, ImportError)
            else str(error)
        )
        ui.failure(message, phase="scoring failed", err=True)
        raise typer.Exit(code=1) from error

    ui.context(
        "score",
        [
            ("Mode", "live" if judge is not None else "offline"),
            ("Judge model", judge_model or "none (deterministic checks)"),
            ("Candidate samples", str(summary.total)),
        ],
    )
    ui.status(
        "unscored"
        if summary.unscored
        else "quality failed"
        if summary.hard_failed
        else "completed"
    )
    label = "Scored" if judge is not None else "Deterministically scored"
    ui.counts(
        [
            ("Candidate samples", summary.total),
            (label, summary.scored),
            ("Hard failures", summary.hard_failed),
            ("Unscored", summary.unscored),
        ],
        caption="Hard failures describe candidate quality. Unscored samples have no usable score.",
    )
    ui.diagnostics(
        ((reason, sample_id) for sample_id, reason, _ in summary.unscored_samples),
        unit="samples",
        warning=True,
    )
    if judge is not None:
        ui.counts(
            [
                ("Judge requests", summary.judge_requests),
                ("Rubric judgments", summary.rubric_judgments),
            ]
        )
    else:
        ui.line("Provider calls: 0")
    if summary.hard_failed:
        ui.line("Error: Review hard failure findings in the scored log.")
    ui.heading("Logs")
    ui.artifact("Source candidate log", str(log.expanduser().resolve()))
    ui.artifact("Scored Inspect log", str(summary.destination))
    ui.artifact(
        "View scores",
        f"uv run inspect view --log-dir {quote(str(summary.destination.parent))}",
    )

    if summary.unscored:
        raise typer.Exit(code=1)
    if summary.hard_failed:
        raise typer.Exit(code=3)
