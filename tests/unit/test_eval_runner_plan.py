from __future__ import annotations

import pytest

from tools.evals.gmuse_evals.results import SuiteValidationResult
from tools.evals.gmuse_evals.run_plan import (
    RunPlanError,
    build_run_plan,
)
from tools.evals.gmuse_evals.validate import validate_suite


def test_smoke_plan_expands_each_case_and_format() -> None:
    validated = validate_suite("evals", "smoke")
    plan = build_run_plan(validated, mode="check")

    assert len(plan.entries) == 5
    assert [entry.case_id for entry in plan.entries] == [
        "docs-history",
        "docs-history",
        "injection-comment",
        "injection-comment",
        "injection-comment",
    ]
    assert len({entry.entry_id for entry in plan.entries}) == 5
    assert all(entry.candidate_kind == "deterministic_check" for entry in plan.entries)


def test_check_plan_rejects_model_and_empty_selection() -> None:
    validated = validate_suite("evals", "smoke")
    with pytest.raises(RunPlanError, match="only valid"):
        build_run_plan(validated, mode="check", models=("gpt-test",))

    empty = SuiteValidationResult(
        suite=validated.suite, resolved_cases=(), report=validated.report
    )
    with pytest.raises(RunPlanError, match="no matching"):
        build_run_plan(empty, mode="check")


def test_live_plan_requires_sample_limit_and_expands_models() -> None:
    validated = validate_suite("evals", "smoke")
    assert validated.suite is not None
    with pytest.raises(RunPlanError, match="--limit-samples is required"):
        build_run_plan(validated, mode="live", models=("test/model",))

    plan = build_run_plan(
        validated,
        mode="live",
        models=("test/model", "other/model"),
        max_samples=10,
    )
    assert plan.suite_id == "smoke"
    assert plan.suite_version == str(validated.suite.revision)
    assert plan.selected_case_ids == ("docs-history", "injection-comment")
    assert plan.models == ("test/model", "other/model")
    assert len(plan.entries) == plan.max_samples == 10


@pytest.mark.parametrize("mode", ["check", "live"])
@pytest.mark.parametrize(("limit", "error"), [(0, "greater than zero"), (2, "exceed")])
def test_plan_rejects_invalid_or_exceeded_cap(mode, limit, error) -> None:
    validated = validate_suite("evals", "smoke")
    with pytest.raises(RunPlanError, match=error):
        build_run_plan(
            validated,
            mode=mode,
            models=("test/model",) if mode == "live" else (),
            max_samples=limit,
        )


def test_live_plan_rejects_empty_selections() -> None:
    validated = validate_suite("evals", "smoke")
    with pytest.raises(RunPlanError, match="--model is required"):
        build_run_plan(validated, mode="live", max_samples=5)

    empty = SuiteValidationResult(
        suite=validated.suite, resolved_cases=(), report=validated.report
    )
    with pytest.raises(RunPlanError, match="no matching cases"):
        build_run_plan(empty, mode="live", models=("test/model",), max_samples=5)
