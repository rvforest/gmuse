"""Exercise the capped live candidate workflow without provider access."""

from pathlib import Path

import pytest
from inspect_ai.log import read_eval_log
from click import unstyle
from typer.testing import CliRunner

from tools.evals.gmuse_evals import cli
from tools.evals.gmuse_evals.cli import app
from tools.evals.gmuse_evals.inspect_runner import run_inspect_plan


@pytest.mark.parametrize(
    ("options", "message"),
    [
        (["--limit-samples", "5"], "--model is required"),
        (
            [
                "--model",
                "test/first",
                "--model",
                "test/second",
                "--model",
                "test/third",
            ],
            "exceed --limit-samples 10",
        ),
        (["--model", "test/model", "--limit-samples", "1"], "exceed --limit-samples"),
        (
            ["--model", "test/model", "--limit-samples", "5", "--suite", "missing"],
            "Error:",
        ),
    ],
)
def test_live_rejects_incomplete_or_oversized_selection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: list[str], message: str
) -> None:
    def unexpected_execution(*args, **kwargs):
        pytest.fail("selection must be validated before execution")

    monkeypatch.setattr(cli, "run_inspect_plan", unexpected_execution)
    result = CliRunner().invoke(
        app, ["run", "--mode", "live", "--log-dir", str(tmp_path / "logs"), *options]
    )
    assert result.exit_code == 2
    assert message in unstyle(result.output)
    assert not (tmp_path / "logs").exists()


def test_live_runs_append_independent_logs_to_the_same_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    requests = 0

    def response(**kwargs) -> str:
        nonlocal requests
        requests += 1
        return "docs: update documentation"

    def mock_run(plan, **kwargs):
        return run_inspect_plan(plan, response_generator=response, **kwargs)

    monkeypatch.setattr(cli, "run_inspect_plan", mock_run)
    args = [
        "run",
        "--mode",
        "live",
        "--suite",
        "smoke",
        "--format",
        "conventional",
        "--model",
        "test/model",
        "--log-dir",
        str(tmp_path),
    ]
    runner = CliRunner()
    for _ in range(2):
        result = runner.invoke(app, args)
        assert result.exit_code == 0, unstyle(result.output)
        assert "Completed entries: 2" in " ".join(unstyle(result.output).split())

    logs = [read_eval_log(path) for path in tmp_path.glob("*.eval")]
    assert len(logs) == 2
    assert len({log.metadata["run_id"] for log in logs}) == 2
    assert all(log.metadata["max_samples"] == 10 for log in logs)
    assert requests == 4


def test_live_rejects_invalid_log_destination(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent_file = tmp_path / "file"
    parent_file.touch()

    def response(**kwargs) -> str:
        pytest.fail("an invalid log path must fail before calling a provider")

    def mock_run(plan, **kwargs):
        return run_inspect_plan(plan, response_generator=response, **kwargs)

    monkeypatch.setattr(cli, "run_inspect_plan", mock_run)
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--mode",
            "live",
            "--model",
            "test/model",
            "--limit-samples",
            "5",
            "--log-dir",
            str(parent_file / "logs"),
        ],
    )
    assert result.exit_code == 1
    assert "Error:" in unstyle(result.output)
