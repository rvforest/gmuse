"""Failure handling contracts using native Inspect logs without provider calls."""

from pathlib import Path

import pytest
from inspect_ai.log import read_eval_log
from typer.testing import CliRunner

from tools.evals.gmuse_evals import cli, inspect_runner, preflight
from tools.evals.gmuse_evals.execution import execute_entry
from tools.evals.gmuse_evals.run_plan import build_run_plan
from tools.evals.gmuse_evals.validate import validate_suite


@pytest.mark.parametrize(
    ("message", "category", "shared"),
    [
        ("authentication rejected secret-fixture-token", "authentication", True),
        ("rate limit secret-fixture-token", "rate_limit", True),
        ("503 service unavailable secret-fixture-token", "provider_unavailable", True),
        ("connection lost secret-fixture-token", "network", True),
        ("request timed out secret-fixture-token", "timeout", False),
        ("empty response secret-fixture-token", "empty_response", False),
        ("maximum context length exceeded: 150000 tokens", "context_length", False),
        ("maximum context length exceeded: 4290 tokens", "context_length", False),
    ],
)
def test_runtime_failure_preserves_independent_work_and_native_errors(
    tmp_path, monkeypatch, message, category, shared
):
    calls = []

    def execute(entry, **kwargs):
        def response():
            calls.append(entry.model)
            if entry.model == "test/bad":
                raise RuntimeError(message)
            return "chore: describe fixture changes"

        return execute_entry(entry, response_generator=response)

    monkeypatch.setattr(inspect_runner, "execute_entry", execute)

    def run(plan, **kwargs):
        return inspect_runner.run_inspect_plan(
            plan, response_generator=lambda: "unused", **kwargs
        )

    monkeypatch.setattr(cli, "run_inspect_plan", run)
    result = CliRunner().invoke(
        cli.app,
        [
            "run",
            "--mode",
            "live",
            "--format",
            "conventional",
            "--model",
            "test/bad",
            "--model",
            "test/good",
            "--log-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1, result.output
    assert category in result.output and "2 entries" in result.output
    assert calls.count("test/bad") == (1 if shared else 2)
    assert calls.count("test/good") == 2
    (location,) = tmp_path.glob("*.eval")
    log = read_eval_log(location)
    assert log.samples is not None
    assert len(log.samples) == 4
    failures = [sample for sample in log.samples if sample.error]
    assert len(failures) == 2
    assert all(sample.output.completion for sample in log.samples if not sample.error)
    assert "secret-fixture-token" not in log.model_dump_json()
    assert "secret-fixture-token" not in result.output


def test_missing_credentials_preflight_creates_no_eval_log(tmp_path, monkeypatch):
    import gmuse.credentials as credentials

    monkeypatch.setattr(credentials, "get_managed_variables", lambda: set())
    monkeypatch.setattr(credentials, "_read_keyring_value", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = CliRunner().invoke(
        cli.app,
        [
            "run",
            "--mode",
            "live",
            "--model",
            "openai/gpt-4.1-mini",
            "--log-dir",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1, result.output
    assert "OPENAI_API_KEY" in result.output and "gmuse auth" in result.output
    assert not list(tmp_path.glob("*.eval"))


@pytest.mark.parametrize("source", ["env", "keyring"])
def test_preflight_uses_production_credential_resolution(monkeypatch, source):
    import gmuse.credentials as credentials

    monkeypatch.setattr(credentials, "get_managed_variables", lambda: set())
    monkeypatch.setattr(
        credentials,
        "_read_keyring_value",
        lambda *a, **k: "fixture-key" if source == "keyring" else None,
    )
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    if source == "env":
        monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    preflight.check_model("openai/gpt-4.1-mini")


@pytest.mark.parametrize(
    "options",
    [
        ["--history-depth", "-1"],
        ["--max-chars", "0"],
        ["--temperature", "nan"],
        ["--max-tokens", "0"],
    ],
)
def test_invalid_arguments_fail_before_inspect(tmp_path, options):
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--log-dir", str(tmp_path), *options]
    )
    assert result.exit_code == 2, result.output
    assert not list(tmp_path.glob("*.eval"))


def test_unwritable_output_fails_before_execution(tmp_path, monkeypatch):
    def denied(*args, **kwargs):
        raise PermissionError("test denial")

    monkeypatch.setattr(preflight, "TemporaryFile", denied)
    result = CliRunner().invoke(
        cli.app, ["run", "--mode", "check", "--log-dir", str(tmp_path)]
    )
    assert result.exit_code == 1
    assert "Choose a writable" in result.output
    assert not list(tmp_path.glob("*.eval"))


def test_fixture_failure_skips_only_affected_fixture(tmp_path, monkeypatch):
    from tools.evals.gmuse_evals import execution
    from tools.evals.gmuse_evals.git_reconstruct import ReconstructionError

    plan = build_run_plan(validate_suite("evals", "smoke"), mode="check")
    fixture_id = plan.entries[0].fixture.id
    reconstruct = execution.reconstruct_fixture
    calls = []

    def broken(fixture):
        calls.append(fixture.id)
        if fixture.id == fixture_id:
            raise ReconstructionError("staged diff digest mismatch")
        return reconstruct(fixture)

    monkeypatch.setattr(execution, "reconstruct_fixture", broken)
    run = inspect_runner.run_inspect_plan(plan, log_dir=tmp_path)
    assert calls.count(fixture_id) == 1
    samples = run.logs[0].samples
    assert any(sample.error for sample in samples)
    assert any(not sample.error and sample.output.completion for sample in samples)
    assert all(
        error["category"] == "fixture_setup"
        for item in run.results
        if isinstance(error := item.get("operational_error"), dict)
    )


@pytest.mark.parametrize(
    "failure,shared",
    [
        ("authentication rejected", True),
        ("rate limit", True),
        ("503 service unavailable", True),
        ("request timed out", False),
        ("maximum context length exceeded: 150000 tokens", False),
        ("maximum context length exceeded: 4290 tokens", False),
    ],
)
@pytest.mark.parametrize("concurrent", [False, True])
def test_judge_partial_results_and_native_errors(
    tmp_path, monkeypatch, failure, shared, concurrent
):
    import asyncio
    import json
    from litellm import ModelResponse

    plan = build_run_plan(
        validate_suite("evals", "core"),
        mode="live",
        models=("openai/candidate",),
        formats=("conventional",),
        max_samples=4,
    )
    run = inspect_runner.run_inspect_plan(
        plan,
        log_dir=tmp_path / "source",
        response_generator=lambda: "chore: describe fixture changes",
    )
    source = Path(run.logs[0].location)
    original = source.read_bytes()
    requests = []
    all_started = asyncio.Event()
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")

    async def reply(**kwargs):
        requests.append(kwargs)
        request_number = len(requests)
        if concurrent:
            # Hold provider responses until all four samples are in flight.
            if request_number == 4:
                all_started.set()
            await asyncio.wait_for(all_started.wait(), timeout=5)
        if request_number == 2:
            raise RuntimeError(failure + " secret-fixture-token")
        payload = json.loads(kwargs["messages"][1]["content"])
        style = payload["style_context_applicable"]
        return ModelResponse(
            model="openai/judge",
            choices=[
                {
                    "message": {
                        "role": "assistant",
                        "content": json.dumps(
                            {
                                "judge_output_schema_version": 1,
                                "scores": {
                                    "accuracy": 4,
                                    "message_quality": 4,
                                    "style_context_fit": 4 if style else None,
                                },
                                "usability": "usable",
                                "hard_failure_findings": [],
                                "quality_errors": [],
                                "rationales": {
                                    "accuracy": "Accurate",
                                    "message_quality": "Clear",
                                    "style_context_fit": "Fits" if style else None,
                                    "usability": "Ready to use",
                                },
                            }
                        ),
                    }
                }
            ],
        )

    monkeypatch.setattr("tools.evals.gmuse_evals.judge_provider.acompletion", reply)
    destination = tmp_path / "judged.eval"
    result = CliRunner().invoke(
        cli.app,
        [
            "score",
            "--log",
            str(source),
            "--output",
            str(destination),
            "--judge-model",
            "openai/judge",
        ],
    )
    assert result.exit_code == 1, result.output
    if concurrent:
        assert len(requests) == 4
    elif shared:
        assert 2 <= len(requests) <= 4
    else:
        assert len(requests) == 4
    assert source.read_bytes() == original
    log = read_eval_log(destination)
    assert log.samples is not None
    failures = [sample for sample in log.samples if sample.error]
    assert len(failures) == 5 - len(requests)
    for sample in failures:
        assert sample.scores is not None
        record = sample.scores["gmuse_judge"].metadata
        assert record is not None
        assert record["scoring_status"] == "unscored"
    assert "secret-fixture-token" not in result.output
    assert "secret-fixture-token" not in log.model_dump_json()


def test_judge_preflight_rejects_credentials_and_incompatible_assets(
    tmp_path, monkeypatch
):
    import gmuse.credentials as credentials
    from inspect_ai.log import write_eval_log

    plan = build_run_plan(
        validate_suite("evals", "smoke"),
        mode="live",
        models=("openai/candidate",),
        formats=("conventional",),
        max_samples=2,
    )
    run = inspect_runner.run_inspect_plan(
        plan,
        log_dir=tmp_path / "source",
        response_generator=lambda: "chore: describe fixture changes",
    )
    source = Path(run.logs[0].location)
    destination = tmp_path / "judged.eval"
    args = [
        "score",
        "--log",
        str(source),
        "--output",
        str(destination),
        "--judge-model",
        "openai/judge",
    ]
    monkeypatch.setattr(credentials, "get_managed_variables", lambda: set())
    monkeypatch.setattr(credentials, "_read_keyring_value", lambda *a, **k: None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 1 and "OPENAI_API_KEY" in result.output
    assert not destination.exists()
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    run.logs[0].samples[0].metadata["fixture_revision"] = 999
    incompatible = tmp_path / "incompatible.eval"
    write_eval_log(run.logs[0], incompatible)
    args[2] = str(incompatible)
    result = CliRunner().invoke(cli.app, args)
    assert result.exit_code == 1 and "incompatible" in result.output
    assert not destination.exists()


def test_framework_failure_is_operational_and_preserves_partial_scores(
    tmp_path, monkeypatch
):
    from inspect_ai.scorer import Score
    from tools.evals.gmuse_evals import inspect_scorers

    plan = build_run_plan(validate_suite("evals", "smoke"), mode="check")
    run = inspect_runner.run_inspect_plan(plan, log_dir=tmp_path / "source")
    source = Path(run.logs[0].location)
    original = source.read_bytes()

    def interrupted(log, cases, name, judge):
        log.samples[0].scores = {name: Score(value=1)}
        raise inspect_scorers.InspectScoringExecutionError(
            "Scoring execution interrupted."
        )

    monkeypatch.setattr(inspect_scorers, "_attach_scores", interrupted)
    destination = tmp_path / "partial.eval"
    result = CliRunner().invoke(
        cli.app, ["score", "--log", str(source), "--output", str(destination)]
    )
    assert result.exit_code == 1, result.output
    partial = read_eval_log(destination)
    assert partial.samples is not None
    assert partial.samples[0].scores is not None
    assert partial.samples[0].scores["gmuse_deterministic"].value == 1
    assert source.read_bytes() == original


def test_quality_failure_has_separate_exit_status(tmp_path, monkeypatch):
    def run(plan, **kwargs):
        return inspect_runner.run_inspect_plan(
            plan, response_generator=lambda: "x" * 100, **kwargs
        )

    monkeypatch.setattr(cli, "run_inspect_plan", run)
    result = CliRunner().invoke(
        cli.app,
        [
            "run",
            "--mode",
            "check",
            "--format",
            "conventional",
            "--log-dir",
            str(tmp_path / "source"),
        ],
    )
    assert result.exit_code == 3, result.output
    (source,) = (tmp_path / "source").glob("*.eval")
    samples = read_eval_log(source).samples
    assert samples is not None
    assert all(sample.error is None for sample in samples)
    result = CliRunner().invoke(
        cli.app,
        ["score", "--log", str(source), "--output", str(tmp_path / "quality.eval")],
    )
    assert result.exit_code == 3, result.output


def test_known_judge_failure_skips_later_samples(tmp_path, monkeypatch):
    from tools.evals.gmuse_evals import inspect_scorers
    from tools.evals.gmuse_evals.judge import JudgeConfiguration
    from tools.evals.gmuse_evals.scoring import _judge_failure

    plan = build_run_plan(
        validate_suite("evals", "core"),
        mode="live",
        models=("openai/candidate",),
        formats=("conventional",),
        max_samples=4,
    )
    run = inspect_runner.run_inspect_plan(
        plan,
        log_dir=tmp_path / "source",
        response_generator=lambda: "chore: describe fixture changes",
    )
    calls = []

    async def fail(record, sample, case, judge):
        calls.append(sample)
        _judge_failure(record, "authentication")

    monkeypatch.setenv("OPENAI_API_KEY", "fixture-key")
    monkeypatch.setattr(inspect_scorers, "score_with_judge", fail)
    summary = inspect_scorers.score_inspect_log(
        Path(run.logs[0].location),
        tmp_path / "judged.eval",
        judge=JudgeConfiguration(model="openai/judge"),
        max_samples=4,
    )
    assert len(calls) == 1
    assert summary.unscored == 4
    log = read_eval_log(summary.destination)
    assert log.samples is not None
    assert all(sample.error for sample in log.samples)
    explanations = []
    for sample in log.samples:
        assert sample.scores is not None
        explanations.append(sample.scores["gmuse_judge"].explanation or "")
    assert (
        sum("Skipped after a shared judge failure" in text for text in explanations)
        == 3
    )
