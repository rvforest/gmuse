"""Run eval plans through Inspect AI and collect results with lazy imports."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import TYPE_CHECKING, Any

from gmuse.commit import ResponseGenerator

from .errors import SHARED_FAILURES
from .preflight import check_directory, check_model
from .execution import CaseExecutionResult, execute_entry
from .logs import DEFAULT_INSPECT_LOG_DIR, build_run_metadata
from .run_plan import RunPlan
from .scoring_evidence import JUDGE_EVIDENCE_KEY, capture_evidence

if TYPE_CHECKING:
    from inspect_ai.log import EvalLog


def _debug_directory(log_dir: Path) -> Path:
    """Return the debug root beside the canonical ``.gmuse-evals`` root."""
    marker = ".gmuse-evals"
    if marker in log_dir.parts:
        marker_index = log_dir.parts.index(marker)
        return Path(*log_dir.parts[: marker_index + 1]) / "debug"
    return log_dir.parent / "debug"


def build_dataset(plan: RunPlan) -> list[Any]:
    """Build one Inspect ``Sample`` for every selected run entry.

    Args:
        plan: Ordered run entries to convert to Inspect samples.
    """
    from inspect_ai.dataset import Sample

    return [
        Sample(
            input=entry.case_id,
            id=entry.entry_id,
            target="",
            metadata={
                "entry_id": entry.entry_id,
                "case_id": entry.case_id,
                "candidate_kind": entry.candidate_kind,
                "format": entry.generation.format,
                "model": entry.generation.model,
            },
        )
        for entry in plan.entries
    ]


@dataclass(frozen=True, slots=True)
class InspectRunResult:
    """Inspect logs and per-entry metadata returned by orchestration."""

    logs: tuple[Any, ...]
    results: tuple[dict[str, object], ...]
    log_dir: Path


def build_task(
    plan: RunPlan,
    *,
    preserve_debug: bool = False,
    debug_dir: Path | str | None = None,
    result_sink: list[dict[str, object]] | None = None,
    response_generator: ResponseGenerator | None = None,
) -> Any:
    """Build a framework task whose solver invokes gmuse production code.

    Inspect is imported only when a maintainer explicitly builds a runner task;
    importing normal ``gmuse`` modules never requires it.

    Args:
        plan: Selected entries and run metadata. Building a task does not execute
            entries; live entries call providers when the solver runs.
        preserve_debug: Preserve repositories and raw prompts during execution.
        debug_dir: Debug destination passed to :func:`execute_entry`. Supply an
            external path when preserving debug artifacts.
        result_sink: Optional caller-owned list to which the solver appends one
            metadata dictionary for each executed entry.
        response_generator: Optional synchronous response callback for all
            entries; see :data:`gmuse.commit.ResponseGenerator`.

    Returns:
        An Inspect task using gmuse generation with no quality scorer. Callers
        running the task must serialize samples because execution changes the
        process working directory; :func:`run_inspect_plan` enforces this.
    """
    from inspect_ai import Task
    from inspect_ai.model import ModelOutput
    from inspect_ai.solver import solver

    from .inspect_usage import to_inspect_usage

    entries = {entry.entry_id: entry for entry in plan.entries}
    blocked: dict[str | None, str] = {}
    blocked_fixtures: set[str] = set()
    collected = result_sink if result_sink is not None else []

    @solver
    def gmuse_solver() -> Any:
        async def solve(state: Any, _generate: Any) -> Any:
            entry_id = str(state.sample_id)
            entry = entries[entry_id]
            if entry.model in blocked or entry.fixture.id in blocked_fixtures:
                category = blocked.get(entry.model, "fixture_setup")
                metadata: dict[str, object] = {
                    "entry_id": entry_id,
                    "candidate_model": entry.model,
                    "operational_error": {
                        "category": category,
                        "message": "Skipped after a shared execution failure.",
                    },
                }
                collected.append(metadata)
                state.metadata.update(metadata)
                raise RuntimeError("Skipped after a shared execution failure.")
            result: CaseExecutionResult = execute_entry(
                entry,
                preserve_debug=preserve_debug,
                debug_dir=debug_dir,
                response_generator=response_generator,
            )
            metadata = result.as_metadata(entry)
            collected.append(metadata)
            state.metadata = {**(state.metadata or {}), **metadata}
            if (
                plan.capture_judge_evidence
                and result.message is not None
                and result.context is not None
                and result.canonical_staged_diff is not None
            ):
                state.metadata[JUDGE_EVIDENCE_KEY] = capture_evidence(
                    result.canonical_staged_diff, result.context, entry.generation.hint
                ).model_dump(mode="json", exclude_defaults=True)
            state.output = ModelOutput.from_content(
                model=entry.model or "deterministic-check",
                content=result.message or "",
                error=(
                    result.operational_error.message
                    if result.operational_error is not None
                    else None
                ),
            )
            state.output.metadata = metadata
            if result.usage is not None:
                state.output.usage = to_inspect_usage(result.usage)
            if result.message is not None:
                # The production prompt stays private. Show the saved response in
                # Messages as well as the sample's native ModelOutput.
                state.messages.append(state.output.choices[0].message)
            if result.operational_error is not None:
                if result.operational_error.category == "fixture_setup":
                    blocked_fixtures.add(entry.fixture.id)
                if result.operational_error.category in SHARED_FAILURES:
                    blocked[entry.model] = result.operational_error.category
                raise RuntimeError(result.operational_error.message)
            return state

        return solve

    metadata = build_run_metadata(
        execution_mode=plan.mode,
        suite_id=plan.suite_id,
        suite_version=plan.suite_version,
        selected_case_ids=plan.selected_case_ids,
        selected_model_ids=plan.models,
        prompt_version="1.0.0",
        effective_generation_defaults=plan.overrides,
        max_samples=plan.max_samples,
        deterministic_output_policy=(
            "format_valid_v1" if plan.mode == "check" else None
        ),
    )
    if plan.capture_judge_evidence:
        metadata["judge_evidence_captured"] = True
    return Task(
        dataset=build_dataset(plan),
        solver=gmuse_solver(),
        scorer=None,
        model="mockllm/deterministic",
        metadata=metadata,
        name=f"gmuse-{plan.suite_id}-{plan.mode}-candidates",
        description=(
            f"Generate candidate commit messages with {', '.join(plan.models)}."
            if plan.models
            else "Generate deterministic candidate commit messages for an offline check."
        ),
        fail_on_error=False,
        continue_on_fail=True,
        score_on_error=True,
    )


def _save_candidate_usage(log: EvalLog) -> None:
    from inspect_ai.log import write_eval_log

    from .inspect_usage import add_usage

    # Inspect accounts for calls made through its own model APIs. Generation
    # goes through gmuse, so lift the reported usage from the saved outputs.
    has_usage = False
    for sample in log.samples or []:
        if (usage := sample.output.usage) is not None:
            has_usage = True
            add_usage(sample.model_usage, sample.output.model, usage)
            add_usage(sample.role_usage, "candidate", usage)
            add_usage(log.stats.model_usage, sample.output.model, usage)
            add_usage(log.stats.role_usage, "candidate", usage)
    if has_usage:
        location = Path(log.location)
        with TemporaryDirectory(dir=location.parent) as directory:
            updated = Path(directory) / location.name
            write_eval_log(log, updated, format="eval")
            updated.replace(location)


def run_inspect_plan(
    plan: RunPlan,
    *,
    log_dir: Path | str | None = None,
    preserve_debug: bool = False,
    response_generator: ResponseGenerator | None = None,
) -> InspectRunResult:
    """Execute a plan serially using Inspect's native eval/log pipeline.

    The solver uses gmuse's provider client for live entries. Inspect records
    output and metadata without scoring message quality. Synthetic fixture
    evidence is stored only when the plan opts in.

    Args:
        plan: Selected entries and run metadata. Live entries make provider
            calls unless a response generator is supplied.
        log_dir: Inspect log destination, defaulting to ``.gmuse-evals/inspect``.
        preserve_debug: Preserve repository copies and raw prompt files under
            the enclosing ``.gmuse-evals/debug`` directory, or ``debug`` beside
            a custom log directory. These artifacts outlive temporary fixtures.
        response_generator: Optional synchronous response callback for all
            entries; see :data:`gmuse.commit.ResponseGenerator`.

    Returns:
        Inspect logs, collected per-entry metadata, and the resolved log path.
        Entry failures remain in the results so later entries can execute.

    Raises:
        OSError: If the log directory cannot be created.
        ImportError: If the optional Inspect dependency is unavailable.
    """
    from inspect_ai import eval as inspect_eval

    resolved_log_dir = (
        (Path(log_dir) if log_dir is not None else DEFAULT_INSPECT_LOG_DIR)
        .expanduser()
        .resolve()
    )
    check_directory(resolved_log_dir)
    if plan.mode == "live" and response_generator is None:
        for model in plan.models:
            check_model(model)
    if preserve_debug:
        check_directory(_debug_directory(resolved_log_dir))
    results: list[dict[str, object]] = []
    task = build_task(
        plan,
        preserve_debug=preserve_debug,
        debug_dir=(_debug_directory(resolved_log_dir) if preserve_debug else None),
        result_sink=results,
        response_generator=response_generator,
    )
    logs = inspect_eval(
        task,
        model="mockllm/deterministic",
        log_dir=str(resolved_log_dir),
        log_format="eval",
        display="none",
        score=False,
        fail_on_error=False,
        continue_on_fail=True,
        # Fixture execution changes process cwd; never overlap sample execution.
        max_samples=1,
    )
    for log in logs:
        _save_candidate_usage(log)
    return InspectRunResult(tuple(logs), tuple(results), resolved_log_dir)


__all__ = ["InspectRunResult", "build_dataset", "build_task", "run_inspect_plan"]
