"""Presentation contracts independent of provider and framework execution."""

from pathlib import Path
from types import SimpleNamespace

import pytest
from click import unstyle
from typer.testing import CliRunner

from tools.evals.gmuse_evals import cli
from tools.evals.gmuse_evals.inspect_scorers import InspectScoringSummary
from tools.evals.gmuse_evals.preflight import PreflightError


def _run(monkeypatch, results, *, status="success"):
    monkeypatch.setattr(cli, "_warn_on_unpinned_inputs", lambda _: None)
    monkeypatch.setattr(
        cli,
        "run_inspect_plan",
        lambda *a, **k: SimpleNamespace(
            results=results,
            logs=[SimpleNamespace(location="candidates.eval", status=status)],
            log_dir=Path("logs with spaces/[literal]/a-very-long-directory-name"),
        ),
    )


@pytest.mark.parametrize(
    ("results", "status", "exit_code", "outcome"),
    [
        ([{"validation": {"valid": True}}] * 2, "success", 0, "completed"),
        ([{"validation": {"valid": False}}] * 2, "success", 3, "quality failed"),
        ([{"validation": {"valid": True}}], "error", 1, "partially completed"),
        ([], "error", 1, "partially completed"),
        (
            [{"operational_error": {"category": "network"}}] * 2,
            "error",
            1,
            "operationally failed",
        ),
    ],
)
def test_run_outcomes(monkeypatch, results, status, exit_code, outcome):
    _run(monkeypatch, results, status=status)
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"]
    )
    assert result.exit_code == exit_code, unstyle(result.output)
    assert f"Status: {outcome}" in unstyle(result.output)
    assert unstyle(result.output).startswith("\ngmuse eval / run\n\nSuite:")
    assert "Result" in unstyle(result.output) and "Count" in unstyle(result.output)
    assert "────────────────" in unstyle(result.output)
    assert "\n\nStatus:" in unstyle(result.output)
    assert "\n\nLogs\n" in unstyle(result.output)
    assert "Completed entries:" in unstyle(result.output)
    assert "Operational errors:" in unstyle(result.output)
    assert "Skipped:" in unstyle(result.output)
    assert "candidate quality" in unstyle(result.output)
    assert (
        unstyle(result.output)
        .rstrip()
        .endswith(
            "View candidates:\nuv run inspect view --log-dir "
            "'logs with spaces/[literal]/a-very-long-directory-name'"
        )
    )


def test_diagnostics_group_by_cause_across_models(monkeypatch):
    _run(
        monkeypatch,
        [
            {"candidate_model": model, "operational_error": {"category": "network"}}
            for model in ("test/first", "test/second")
        ],
    )
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"]
    )
    assert result.exit_code == 1
    assert unstyle(result.output).count("network (2 entries)") == 1
    assert unstyle(result.output).count("Check connectivity") == 1
    assert "Affected: test/first, test/second" in unstyle(result.output)
    assert unstyle(result.output).index("Affected:") < unstyle(result.output).index(
        "Candidate Inspect log:"
    )


def test_preflight_failure_panel(monkeypatch):
    def failed(*a, **k):
        raise PreflightError("Check gmuse auth status.")

    monkeypatch.setattr(cli, "run_inspect_plan", failed)
    result = CliRunner().invoke(cli.app, ["run", "--mode", "check"])
    assert result.exit_code == 1
    assert "Status: preflight failed" in unstyle(result.output)
    assert "Error:\nCheck gmuse auth status." in unstyle(result.output)
    assert "Candidate Inspect log:" not in unstyle(result.output)


def test_unscored_samples_are_grouped_and_identified(monkeypatch, tmp_path):
    monkeypatch.setattr(
        cli,
        "score_inspect_log",
        lambda *a, **k: InspectScoringSummary(
            total=3,
            scored=1,
            unscored=2,
            hard_failed=0,
            destination=tmp_path / "scores.eval",
            unscored_samples=(
                ("sample-a", "network", None),
                ("sample-b", "network", "private detail must not be rendered"),
            ),
        ),
    )
    result = CliRunner().invoke(
        cli.app, ["score", "--log", "source.eval", "--output", "scores.eval"]
    )
    assert result.exit_code == 1
    assert "Status: unscored" in unstyle(result.output)
    assert unstyle(result.output).count("network (2 samples)") == 1
    assert "Affected: sample-a, sample-b" in unstyle(result.output)
    assert "private detail" not in unstyle(result.output)
    assert unstyle(result.output).index("Affected:") < unstyle(result.output).index(
        "Scored Inspect log:"
    )


@pytest.mark.parametrize("width", [32, 80])
@pytest.mark.parametrize("disable", [None, "NO_COLOR", "TERM", "CLICOLOR"])
def test_redirected_and_color_disabled_output(monkeypatch, width, disable):
    _run(monkeypatch, [{"validation": {"valid": True}}] * 2)
    for name in ("NO_COLOR", "FORCE_COLOR", "CLICOLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COLUMNS", str(width))
    if disable:
        monkeypatch.setenv(disable, "dumb" if disable == "TERM" else "0")
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"], color=True
    )
    assert result.exit_code == 0, unstyle(result.output)
    assert "\x1b[" not in result.output
    assert "Status: completed" in unstyle(result.output)
    assert "\nCandidate Inspect log:\ncandidates.eval\n\nView candidates:\n" in unstyle(
        result.output
    )
    assert "[literal]" in unstyle(result.output)
    assert "'logs with spaces/[literal]/a-very-long-directory-name'\n" in unstyle(
        result.output
    )


def test_terminal_styles_include_bold_affected_models(monkeypatch):
    for name in ("NO_COLOR", "TERM", "CLICOLOR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    _run(
        monkeypatch,
        [{"candidate_model": "test/bad", "operational_error": {"category": "network"}}]
        * 2,
    )
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"], color=True
    )
    assert result.exit_code == 1
    assert "\x1b[31mError:" in result.output
    assert "\x1b[1mtest/bad" in result.output
    assert "\x1b[1mCandidate Inspect log:" in result.output
    assert "\x1b[1mView candidates:" in result.output


def test_validation_groups_repeated_asset_diagnostics(monkeypatch):
    from tools.evals.gmuse_evals.models import ValidationIssue
    from tools.evals.gmuse_evals.validate import validate_suite

    validated = validate_suite("evals", "smoke")
    validated.report.status = "failed"
    validated.report.errors = [
        ValidationIssue(
            message="Reconstruct fixture and check its digest.", asset_id=identifier
        )
        for identifier in ("fixture-a", "fixture-b")
    ]
    monkeypatch.setattr(cli, "validate_suite", lambda *a, **k: validated)
    result = CliRunner().invoke(cli.app, ["validate"])
    assert result.exit_code == 1
    assert unstyle(result.output).count("Reconstruct fixture") == 1
    assert "Affected: fixture-a" in unstyle(result.output)
    assert "Affected: fixture-b" in unstyle(result.output)
    assert "Error:" in unstyle(result.output)


def test_narrow_preflight_keeps_status_readable(monkeypatch):
    monkeypatch.setenv("COLUMNS", "32")

    def failed(*a, **k):
        raise PreflightError("Choose a writable output directory.")

    monkeypatch.setattr(cli, "run_inspect_plan", failed)
    result = CliRunner().invoke(cli.app, ["run", "--mode", "check"])
    assert result.exit_code == 1
    assert "Status: preflight failed" in unstyle(result.output)
    assert "Choose a writable" in unstyle(result.output)


def test_count_explanation_uses_terminal_width(monkeypatch):
    _run(monkeypatch, [{"validation": {"valid": True}}] * 2)
    monkeypatch.setenv("COLUMNS", "100")
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"]
    )
    assert result.exit_code == 0
    assert (
        "Validation failures describe candidate quality; skipped entries have no result.\n"
        in unstyle(result.output)
    )


@pytest.mark.parametrize("disable", ["NO_COLOR", "CLICOLOR"])
def test_color_disabled_terminal_preserves_bold_labels(monkeypatch, disable):
    for name in ("NO_COLOR", "CLICOLOR", "TERM"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setenv(disable, "1" if disable == "NO_COLOR" else "0")
    _run(monkeypatch, [{"validation": {"valid": True}}] * 2)
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--format", "conventional"], color=True
    )
    assert result.exit_code == 0, unstyle(result.output)
    assert "\x1b[1mLogs" in result.output
    assert "\x1b[1mCandidate Inspect log:" in result.output
    assert "\x1b[1mView candidates:" in result.output
    assert "\x1b[32m" not in result.output
    assert "\x1b[1;32m" not in result.output


@pytest.mark.parametrize("terminal", [False, True])
def test_long_failure_paths_remain_copyable(monkeypatch, tmp_path, terminal):
    monkeypatch.setenv("COLUMNS", "32")
    if terminal:
        monkeypatch.setenv("FORCE_COLOR", "1")
        monkeypatch.delenv("TERM", raising=False)
    else:
        monkeypatch.delenv("FORCE_COLOR", raising=False)
    path = tmp_path / ("long-directory-" * 8) / "instructions.md"
    result = CliRunner().invoke(
        cli.app,
        ["run", "--mode", "check", "--repository-instructions", str(path)],
        color=True,
    )
    assert result.exit_code == 2
    assert str(path) in unstyle(result.output)


@pytest.mark.parametrize("terminal", [False, True])
def test_validation_issue_paths_remain_copyable(monkeypatch, terminal):
    from tools.evals.gmuse_evals.models import ValidationIssue
    from tools.evals.gmuse_evals.validate import validate_suite

    monkeypatch.setenv("COLUMNS", "32")
    if terminal:
        monkeypatch.setenv("FORCE_COLOR", "1")
        monkeypatch.delenv("TERM", raising=False)
    else:
        monkeypatch.delenv("FORCE_COLOR", raising=False)
    path = "/tmp/" + "long-directory/" * 8 + "fixture.toml"
    validated = validate_suite("evals", "smoke")
    validated.report.status = "failed"
    validated.report.errors = [ValidationIssue(message="Invalid asset", path=path)]
    monkeypatch.setattr(cli, "validate_suite", lambda *a, **k: validated)
    result = CliRunner().invoke(cli.app, ["validate"], color=True)
    assert result.exit_code == 1
    assert path in unstyle(result.output)
