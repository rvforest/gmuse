"""Exercise native judging on a saved, capped comparison of synthetic fixtures."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from inspect_ai.event import ModelEvent
from inspect_ai.log import read_eval_log, write_eval_log
from litellm import ModelResponse
from typer.testing import CliRunner

from tools.evals.gmuse_evals.cli import app
from tools.evals.gmuse_evals.inspect_runner import run_inspect_plan
from tools.evals.gmuse_evals.inspect_scorers import JUDGE_SCORER_NAME
from tools.evals.gmuse_evals.run_plan import Guardrails, build_run_plan
from tools.evals.gmuse_evals.validate import validate_suite


def test_judge_saved_curated_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plan = build_run_plan(
        validate_suite("evals", "core"),
        mode="live",
        models=("openai/candidate-alpha", "openai/candidate-beta"),
        formats=("conventional",),
        guardrails=Guardrails(max_samples=8),
    )
    assert len(plan.entries) == 8
    responses = iter(
        "x" * 90 if index == 0 else f"chore: candidate response {index}"
        for index in range(len(plan.entries))
    )
    run = run_inspect_plan(
        plan, log_dir=tmp_path / "source", response_generator=lambda: next(responses)
    )
    source = Path(run.logs[0].location)
    original = source.read_bytes()
    assert run.logs[0].metadata["judge_evidence_captured"] is True
    assert "judge_evidence" not in run.results[0]
    source_samples = run.logs[0].samples
    assert source_samples is not None
    assert all(
        sample.metadata["judge_evidence"]["staged_diff"] for sample in source_samples
    )
    assert all(
        "judge_evidence" not in sample.output.metadata for sample in source_samples
    )

    requests = []

    judge_name = "openrouter/anthropic/fixture-judge"
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-credential")

    async def reply(*, model, messages, api_key, timeout, max_tokens, num_retries):
        assert model == judge_name
        assert api_key == "fixture-credential"
        assert num_retries == 0 and timeout == 30 and max_tokens == 1000
        assert [message["role"] for message in messages] == ["system", "user"]
        assert "candidate-alpha" not in messages[1]["content"]
        assert "candidate-beta" not in messages[1]["content"]
        payload = json.loads(messages[1]["content"])
        requests.append(payload["generated_message"])
        if payload["generated_message"].endswith(" 1"):
            completion = "fixture-only invalid response"
        elif payload["generated_message"].endswith(" 2"):
            raise TimeoutError("simulated provider timeout")
        else:
            style = payload["style_context_applicable"]
            completion = json.dumps(
                {
                    "judge_output_schema_version": 1,
                    "scores": {
                        "accuracy": 3,
                        "message_quality": 4,
                        "style_context_fit": 3 if style else None,
                    },
                    "usability": "usable",
                    "hard_failure_findings": (
                        ["privacy_leak"]
                        if payload["generated_message"].endswith(" 3")
                        else []
                    ),
                    "quality_errors": [],
                    "rationales": {
                        "accuracy": "Fixture judgment",
                        "message_quality": "Clear",
                        "style_context_fit": "Fits" if style else None,
                        "usability": "Usable",
                    },
                }
            )
        return ModelResponse(
            model=judge_name,
            choices=[{"message": {"role": "assistant", "content": completion}}],
            usage={"prompt_tokens": 10, "completion_tokens": 10, "total_tokens": 20},
        )

    monkeypatch.setattr("tools.evals.gmuse_evals.judge_provider.acompletion", reply)
    runner = CliRunner()
    destination = tmp_path / "judged.eval"
    args = [
        "score",
        "--log",
        str(source),
        "--output",
        str(destination),
        "--judge-model",
        judge_name,
    ]
    refused = runner.invoke(app, args + ["--limit-samples", "7"])
    assert refused.exit_code == 2
    assert "Selected samples 8 exceed --limit-samples 7" in refused.output
    assert not requests and not destination.exists()

    oversized = run.logs[0].model_copy(deep=True)
    oversized.samples.extend(source_samples[:3])
    with monkeypatch.context() as scoped:
        scoped.setattr(
            "tools.evals.gmuse_evals.inspect_scorers._candidate_log",
            lambda *_: (oversized, {}),
        )
        refused = runner.invoke(app, args)
    assert refused.exit_code == 2
    assert "Selected samples 11 exceed --limit-samples 10" in refused.output
    assert not requests and not destination.exists()

    without_capture = run.logs[0].model_copy(deep=True)
    del without_capture.eval.metadata["judge_evidence_captured"]
    uncaptured_source = tmp_path / "without-capture.eval"
    write_eval_log(without_capture, uncaptured_source)
    refused = runner.invoke(
        app, [*args[:2], str(uncaptured_source), *args[3:], "--limit-samples", "8"]
    )
    assert refused.exit_code == 2
    assert "scored offline" in refused.output
    assert not requests and not destination.exists()

    result = runner.invoke(app, args)
    assert result.exit_code == 0, (result.output, result.exception)
    assert "Judge requests: 7" in result.output
    assert "Unscored: 2" in result.output
    assert "Hard failures: 2" in result.output
    assert len(requests) == len(set(requests)) == 7
    assert source.read_bytes() == original
    with destination.open("rb") as stream:
        scored = read_eval_log(stream, resolve_attachments=True)
    assert scored.samples is not None
    assert [s.output for s in scored.samples] == [s.output for s in source_samples]
    scores_by_message = {}
    records_by_message = {}
    for sample in scored.samples:
        assert sample.scores is not None
        score = sample.scores[JUDGE_SCORER_NAME]
        assert score.metadata is not None
        scores_by_message[sample.output.completion] = score
        records_by_message[sample.output.completion] = score.metadata

    invalid = next(s for s in scored.samples if s.output.completion.endswith(" 1"))
    assert scores_by_message[invalid.output.completion].reason == "judge_parse_error"
    assert any(
        isinstance(event, ModelEvent)
        and event.output.completion == "fixture-only invalid response"
        for event in invalid.events
    )
    assert scores_by_message["chore: candidate response 2"].reason == "timeout"
    hard_failed = records_by_message["x" * 90]
    assert hard_failed["judge_status"] == "skipped_hard_failure"
    judge_hard_failed = records_by_message["chore: candidate response 3"]
    assert judge_hard_failed["effective_ratings"]["usability"] == "unusable"
    judged = records_by_message["chore: candidate response 4"]
    assert judged["effective_ratings"]["accuracy"] == 3
    assert judged["judge_configuration"]["model"] == judge_name
    assert not list(tmp_path.rglob(".gmuse-evidence"))
    assert not list(tmp_path.rglob(".gmuse-judge-responses"))


@pytest.mark.parametrize("override", ["--hint", "--repository-instructions"])
def test_live_run_omits_evidence_with_runtime_text(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, override: str
) -> None:
    instructions = tmp_path / "instructions.txt"
    instructions.write_text("Example runtime context")
    log_dir = tmp_path / "inspect"

    def run_with_mocked_candidate(plan, **kwargs):
        return run_inspect_plan(
            plan, **kwargs, response_generator=lambda: "chore: test candidate"
        )

    monkeypatch.setattr(
        "tools.evals.gmuse_evals.cli.run_inspect_plan", run_with_mocked_candidate
    )
    result = CliRunner().invoke(
        app,
        [
            "run",
            "--mode",
            "live",
            "--model",
            "openai/candidate",
            "--limit-samples",
            "5",
            "--yes",
            "--log-dir",
            str(log_dir),
            override,
            str(instructions),
        ],
    )
    assert result.exit_code == 0, result.output
    assert "Judge evidence unavailable" in result.output
    (candidate_log,) = log_dir.glob("*.eval")
    log = read_eval_log(str(candidate_log))
    assert "judge_evidence_captured" not in log.metadata
    assert log.samples
    assert all("judge_evidence" not in sample.metadata for sample in log.samples)


def test_capture_requires_synthetic_fixtures() -> None:
    suite = validate_suite("evals", "smoke")
    case = suite.resolved_cases[0]
    real = replace(case, fixture=case.fixture.model_copy(update={"origin": "real"}))
    plan = build_run_plan(
        replace(suite, resolved_cases=(real,)),
        mode="live",
        models=("openai/candidate",),
        guardrails=Guardrails(max_samples=5),
    )
    assert not plan.capture_judge_evidence
    assert not build_run_plan(suite, mode="check").capture_judge_evidence
