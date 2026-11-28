"""Typer presentation layer for maintainer eval validation."""

from __future__ import annotations

import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import typer
from pydantic import ValidationError

from .inspect_runner import run_inspect_plan
from .inspect_scorers import InspectScoringError, score_inspect_log
from .judge import JudgeConfiguration
from .load import EvalLoadError
from .logs import LogLocationError, locate_log_dir, summarize_results
from .models import SuiteComposition, ValidationIssue
from .run_plan import Guardrails, RunPlanError, build_run_plan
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
            typer.echo(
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
        typer.echo("Warning: could not verify eval checkout provenance.", err=True)
        return
    if status.stdout:
        typer.echo(
            "Warning: eval assets or runner inputs have local changes. The recorded "
            "project revision may be insufficient to reproduce this run.",
            err=True,
        )


def _render_issues(title: str, issues: Sequence[ValidationIssue]) -> None:
    """Render issue objects without coupling validation to Typer."""
    if not issues:
        return
    typer.echo(f"{title}:")
    for issue in issues:
        typer.echo(f"- {issue.render()}")


def _render_composition(composition: SuiteComposition) -> None:
    """Render counted composition without exposing raw asset metadata."""
    if not composition.groups:
        return
    typer.echo("Suite composition")
    for group in composition.groups:
        typer.echo(f"\n{group.name}")
        for entry in group.entries:
            suffix = "case" if entry.case_count == 1 else "cases"
            typer.echo(f"- {entry.label}: {entry.case_count} {suffix}")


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
        typer.echo(f"Validated suite: {suite}")
        typer.echo("Status: failed")
        typer.echo(f"\nErrors:\n- {error}")
        raise typer.Exit(code=1) from error

    report = result.report
    typer.echo(f"Validated suite: {report.suite_id}")
    typer.echo(f"Status: {report.status}")
    if report.status == "failed":
        typer.echo()
        _render_issues("Errors", report.errors)
    _render_issues("Warnings", report.warnings)
    typer.echo(
        f"Cases: {len(result.resolved_cases)}\n"
        f"Fixtures: {len({item.fixture.id for item in result.resolved_cases})}\n"
        f"Warnings: {len(report.warnings)}"
    )
    if report.composition_goals:
        typer.echo("\nComposition goals:")
        for goal in report.composition_goals:
            typer.echo(
                f"- {goal.selector}={goal.value}: observed {goal.observed_cases}, "
                f"required {goal.minimum_cases} ({goal.severity}) - {goal.status}"
            )
    typer.echo()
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
        help=f"Maximum selected samples (live default: {DEFAULT_LIVE_SAMPLE_LIMIT}).",
    ),
    limit_tokens: int | None = typer.Option(None, "--limit-tokens"),
    limit_cost: float | None = typer.Option(None, "--limit-cost"),
    limit_time: int | None = typer.Option(None, "--limit-time"),
    concurrency: int | None = typer.Option(None, "--concurrency"),
    log_dir: Path | None = typer.Option(None, "--log-dir"),
    plan_only: bool = typer.Option(
        False,
        "--plan",
        help="Preview a live run without calling providers or writing logs.",
    ),
    yes: bool = typer.Option(False, "--yes", help="Confirm the displayed live plan."),
    show_config: bool = typer.Option(
        False,
        "--show-config",
        help="Show effective settings in check mode; live always shows them.",
    ),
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
        limit_tokens: Legacy run-wide token limit. Supplying it is unsupported.
        limit_cost: Legacy run-wide cost limit. Supplying it is unsupported.
        limit_time: Legacy run-wide time limit. Supplying it is unsupported.
        concurrency: Requested concurrency. The runner supports serial execution.
        log_dir: Optional destination directory for Inspect logs.
        plan_only: Whether to preview the live selection without running it.
        yes: Whether to confirm live execution without prompting.
        show_config: Whether to display effective generation settings.
        preserve_debug: Whether to save temporary repositories and raw prompts.
        strict_composition: Whether to treat advisory composition shortfalls as errors.

    Raises:
        typer.Exit: If preflight or execution fails, or the maintainer declines.

    Example:
        Run ``python -m tools.evals.gmuse_evals run --mode check --suite smoke``.
    """
    if mode not in {"check", "live"}:
        typer.echo("Error: --mode must be one of: check, live.")
        raise typer.Exit(code=2)
    if plan_only and mode != "live":
        typer.echo("Error: --plan is only valid with --mode live.")
        raise typer.Exit(code=2)
    if repository_instructions is not None:
        try:
            instructions = repository_instructions.read_text(encoding="utf-8")
        except OSError as error:
            typer.echo(f"Error: cannot read repository instructions: {error}")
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
    guardrails = Guardrails(
        max_samples=limit_samples,
        max_tokens=limit_tokens,
        max_cost=limit_cost,
        time_limit=limit_time,
        concurrency=concurrency,
    )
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
            guardrails=guardrails,
        )
    except (EvalLoadError, RunPlanError) as error:
        typer.echo(f"Error: {error}")
        raise typer.Exit(code=2) from error

    if (
        mode == "live"
        and limit_samples is not None
        and plan.planned_entries > limit_samples
    ):
        typer.echo(
            f"Error: planned samples {plan.planned_entries} exceed --limit-samples {limit_samples}."
        )
        typer.echo("No provider calls were made.")
        raise typer.Exit(code=2)

    live_log_dir = None
    if mode == "live":
        try:
            live_log_dir = locate_log_dir(log_dir, explicit=log_dir is not None)
        except (LogLocationError, OSError, RuntimeError) as error:
            typer.echo(f"Error: {error}")
            raise typer.Exit(code=2) from error

    _warn_on_unpinned_inputs(evals_dir)
    typer.echo(f"Run mode: {mode}")
    typer.echo(f"Suite: {plan.suite_id}")
    if mode == "live":
        typer.echo(f"Suite revision: {plan.suite_version}")
        typer.echo(f"Cases: {len(plan.selected_case_ids)}")
    typer.echo(f"Planned entries: {plan.planned_entries}")
    typer.echo(f"Selected cases: {', '.join(plan.selected_case_ids)}")
    if plan.capture_judge_evidence:
        typer.echo(
            "Judge evidence: synthetic diffs and context will be saved in the log"
        )
    elif mode == "live":
        typer.echo(
            "Judge evidence unavailable: live scoring requires synthetic fixtures "
            "and any hints or repository instructions to come from the eval assets."
        )
    formats = dict.fromkeys(entry.generation.format for entry in plan.entries)
    typer.echo(f"Formats: {', '.join(formats)}")
    if plan.models:
        typer.echo(f"Models: {', '.join(plan.models)}")
    if plan.guardrails.max_samples is not None:
        typer.echo(f"Sample limit: {plan.guardrails.max_samples}")
    if live_log_dir is not None:
        typer.echo("Concurrency: 1")
        typer.echo(f"Inspect log directory: {live_log_dir}")
        confirmation = "plan_only" if plan_only else "--yes" if yes else "interactive"
        typer.echo(f"Confirmation: {confirmation}")
    if show_config or mode == "live":
        for entry in plan.entries:
            typer.echo(f"Entry {entry.entry_id}: {entry.generation.as_dict()}")
    if plan_only:
        typer.echo("Provider calls: 0")
        return
    if mode == "check":
        typer.echo("Candidate kind: deterministic_check")
        typer.echo("Provider calls: 0")
    if mode == "live" and not yes:
        if not (sys.stdin.isatty() and sys.stdout.isatty()):
            typer.echo(
                "Error: non-interactive live runs require --yes. "
                "Review the run with --plan before confirming."
            )
            raise typer.Exit(code=2)
        if not typer.confirm("Proceed with live provider calls?", default=False):
            typer.echo("Live eval cancelled. No provider calls were made.")
            raise typer.Exit(code=0)

    try:
        execution = run_inspect_plan(
            plan, log_dir=log_dir, preserve_debug=preserve_debug
        )
    except (OSError, RuntimeError, ValueError) as error:
        typer.echo(f"Error: {error}")
        raise typer.Exit(code=2) from error
    locations = tuple(
        str(getattr(log, "location", ""))
        for log in execution.logs
        if getattr(log, "location", "")
    ) or (str(execution.log_dir),)
    summary = summarize_results(
        list(execution.results),
        planned_entries=plan.planned_entries,
        log_locations=locations,
    )
    typer.echo(f"Inspect log: {', '.join(locations)}")
    typer.echo(f"Completed entries: {summary.completed_entries}")
    typer.echo(f"Validation passed: {summary.validation_passed}")
    typer.echo(f"Validation failed: {summary.validation_failed}")
    typer.echo(f"Operational errors: {summary.operational_errors}")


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
        typer.echo(f"Error: {message}", err=True)
        raise typer.Exit(code=2) from error

    typer.echo(f"Scored Inspect log: {summary.destination}")
    typer.echo(f"Candidate samples: {summary.total}")
    label = "Scored" if judge is not None else "Deterministically scored"
    typer.echo(f"{label}: {summary.scored}")
    typer.echo(f"Hard failures: {summary.hard_failed}")
    typer.echo(f"Unscored: {summary.unscored}")
    if judge is not None:
        typer.echo(f"Judge requests: {summary.judge_requests}")
    else:
        typer.echo("Provider calls: 0")
