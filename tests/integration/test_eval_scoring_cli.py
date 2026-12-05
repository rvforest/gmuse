"""Exercise the maintainer score command on a saved candidate run."""

import re

from pathlib import Path
from datetime import datetime, timezone, tzinfo
from typing import Self

import pytest

from inspect_ai.log import read_eval_log, write_eval_log
from click import unstyle
from typer.testing import CliRunner

from tools.evals.gmuse_evals.cli import app


def test_score_saved_check_run(tmp_path: Path) -> None:
    runner = CliRunner()
    log_dir = tmp_path / "source"
    run = runner.invoke(app, ["run", "--mode", "check", "--log-dir", str(log_dir)])
    assert run.exit_code == 0, unstyle(run.output)
    (source,) = log_dir.glob("*.eval")
    original = source.read_bytes()
    output = tmp_path / "scored.eval"

    args = ["score", "--log", str(source), "--output", str(output)]
    result = runner.invoke(app, args)

    assert result.exit_code == 0, unstyle(result.output)
    assert re.search(r"Deterministically scored:\s+5\b", unstyle(result.output))
    assert "Provider calls: 0" in unstyle(result.output)
    assert source.read_bytes() == original
    with output.open("rb") as stream:
        scored = read_eval_log(stream)
    assert scored.samples is not None
    assert len(scored.samples) == 5
    for sample in scored.samples:
        assert sample.scores is not None
        metadata = sample.scores["gmuse_deterministic"].metadata
        assert metadata is not None
        assert metadata["scoring_status"] == "scored"

    saved = output.read_bytes()
    repeated = runner.invoke(app, args)
    assert repeated.exit_code == 1
    assert output.read_bytes() == saved

    legacy = read_eval_log(source)
    legacy.eval.task = "gmuse-smoke-check"
    assert legacy.samples
    for sample in legacy.samples:
        del sample.metadata["generated_message"]
    legacy_path = tmp_path / "old-candidates.eval"
    write_eval_log(legacy, legacy_path)
    unscored_path = tmp_path / "unscored.eval"
    result = runner.invoke(
        app, ["score", "--log", str(legacy_path), "--output", str(unscored_path)]
    )
    assert result.exit_code == 1, unstyle(result.output)
    assert re.search(r"Unscored:\s+5\b", unstyle(result.output))
    assert unstyle(result.output).count("missing_generated_message") == 1
    assert "Regenerate candidates" in unstyle(result.output)
    unscored = read_eval_log(unscored_path)
    assert unscored.eval.task == "gmuse-smoke-check-checked"
    assert unscored.results
    aggregate, outcomes = unscored.results.scores
    assert aggregate.scored_samples == 0 and aggregate.unscored_samples == 5
    assert outcomes.metrics["unscored_or_hard_failed"].value == 5


def test_score_reports_invalid_log(tmp_path: Path) -> None:
    source = tmp_path / "invalid.eval"
    source.write_bytes(b"not an Inspect log")
    output = tmp_path / "scored.eval"
    result = CliRunner().invoke(
        app, ["score", "--log", str(source), "--output", str(output)]
    )
    assert result.exit_code == 1, unstyle(result.output)
    assert "Error:" in unstyle(result.output)
    assert not output.exists()


@pytest.mark.parametrize(
    "source_completed,expected",
    [
        ("2026-12-05T12:00:00-05:00", "2026-12-05T17:00:00+00:00"),
        ("2026-12-05T20:00:00+05:00", "2026-12-05T16:00:00+00:00"),
        ("2026-12-05T18:00:00Z", "2026-12-05T18:00:00+00:00"),
        ("2026-12-05T16:00:00.000001Z", "2026-12-05T16:00:00.000001+00:00"),
        ("2026-12-05T16:00:00+00:00", "2026-12-05T16:00:00+00:00"),
        ("2026-12-05T18:00:00", "2026-12-05T18:00:00+00:00"),
        (None, "2026-12-05T16:00:00+00:00"),
        ("", "2026-12-05T16:00:00+00:00"),
    ],
)
def test_scoring_preserves_chronology_across_timestamp_formats(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    source_completed: str | None,
    expected: str,
) -> None:
    from tools.evals.gmuse_evals import inspect_scorers
    from tools.evals.gmuse_evals.inspect_runner import run_inspect_plan
    from tools.evals.gmuse_evals.run_plan import build_run_plan
    from tools.evals.gmuse_evals.validate import validate_suite

    plan = build_run_plan(validate_suite("evals", "smoke"), mode="check")
    execution = run_inspect_plan(plan, log_dir=tmp_path / "candidates")
    log = execution.logs[0]
    log.stats.completed_at = source_completed
    source = tmp_path / "source.eval"
    write_eval_log(log, source)
    original = source.read_bytes()
    saved_completed = read_eval_log(source).stats.completed_at

    class FixedDatetime(datetime):
        @classmethod
        def now(cls, tz: tzinfo | None = None) -> Self:
            assert tz == timezone.utc
            return cls(2026, 12, 5, 16, tzinfo=timezone.utc)

    monkeypatch.setattr(inspect_scorers, "datetime", FixedDatetime)
    # Inspect normalizes timestamps when loading logs. Exercise raw offsets as
    # well so the regression cannot pass through normalization alone.
    assert inspect_scorers._latest_timestamp(source_completed) == expected
    output = tmp_path / "scored.eval"
    summary = inspect_scorers.score_inspect_log(source, output)
    scored = read_eval_log(summary.destination)
    assert scored.eval.created == expected
    assert scored.stats.started_at == expected
    assert scored.stats.completed_at == expected
    assert scored.metadata is not None
    assert (
        scored.metadata["scoring"]["candidate_log"]["completed_at"] == saved_completed
    )
    assert source.read_bytes() == original
