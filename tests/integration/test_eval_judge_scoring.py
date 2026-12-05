"""Exercise native judging on a saved, capped comparison of synthetic fixtures."""

import json
from dataclasses import replace
from pathlib import Path

import pytest
from inspect_ai.event import ModelEvent
from inspect_ai.log import read_eval_log, write_eval_log
from litellm import ModelResponse
from click import unstyle
from typer.testing import CliRunner

from tools.evals.gmuse_evals.cli import app
from tools.evals.gmuse_evals.inspect_runner import run_inspect_plan
from tools.evals.gmuse_evals.inspect_scorers import (
    JUDGE_SCORER_NAME,
    OUTCOME_SCORER_NAME,
)
from tools.evals.gmuse_evals.run_plan import build_run_plan
from tools.evals.gmuse_evals.validate import validate_suite


def test_judge_saved_curated_comparison(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    plan = build_run_plan(
        validate_suite("evals", "core"),
        mode="live",
        models=("openai/candidate-alpha", "openai/candidate-beta"),
        formats=("conventional",),
        max_samples=8,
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
        elif payload["generated_message"].endswith(" 7"):
            completion = ""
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
            choices=[
                {
                    "message": {"role": "assistant", "content": completion},
                    "finish_reason": "stop" if completion else "length",
                }
            ],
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
    assert refused.exit_code == 1
    assert "Selected samples 8 exceed --limit-samples 7" in unstyle(refused.output)
    assert not requests and not destination.exists()

    oversized = run.logs[0].model_copy(deep=True)
    oversized.samples.extend(source_samples[:3])
    with monkeypatch.context() as scoped:
        scoped.setattr(
            "tools.evals.gmuse_evals.inspect_scorers._candidate_log",
            lambda *_: (oversized, {}),
        )
        refused = runner.invoke(app, args)
    assert refused.exit_code == 1
    assert "Selected samples 11 exceed --limit-samples 10" in unstyle(refused.output)
    assert not requests and not destination.exists()

    without_capture = run.logs[0].model_copy(deep=True)
    del without_capture.eval.metadata["judge_evidence_captured"]
    uncaptured_source = tmp_path / "without-capture.eval"
    write_eval_log(without_capture, uncaptured_source)
    refused = runner.invoke(
        app, [*args[:2], str(uncaptured_source), *args[3:], "--limit-samples", "8"]
    )
    assert refused.exit_code == 1
    assert "scored offline" in unstyle(refused.output)
    assert not requests and not destination.exists()

    result = runner.invoke(app, args)
    assert result.exit_code == 1, (unstyle(result.output), result.exception)
    assert "Judge requests: 7" in " ".join(unstyle(result.output).split())
    assert "Unscored: 3" in " ".join(unstyle(result.output).split())
    assert "Hard failures: 2" in " ".join(unstyle(result.output).split())
    assert "Rubric judgments: 4" in " ".join(unstyle(result.output).split())
    assert len(requests) == len(set(requests)) == 7
    assert source.read_bytes() == original
    with destination.open("rb") as stream:
        scored = read_eval_log(stream, resolve_attachments=True)
    assert scored.samples is not None
    assert scored.results is not None
    aggregate, outcomes = scored.results.scores
    assert aggregate.scored_samples == 5
    assert aggregate.unscored_samples == 3
    assert aggregate.metrics["hard_failures"].value == 2
    assert outcomes.metrics["unscored_or_hard_failed"].value == 5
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
    exhausted = scores_by_message["chore: candidate response 7"]
    assert exhausted.reason == "empty_response"
    assert exhausted.explanation is not None
    assert "reached its response token limit" in exhausted.explanation
    hard_failed = records_by_message["x" * 90]
    assert hard_failed["judge_status"] == "skipped_hard_failure"
    assert scores_by_message["x" * 90].value == {
        "hard_checks_passed": False,
        "usability": "unusable",
    }
    deterministic_explanation = scores_by_message["x" * 90].explanation
    assert deterministic_explanation is not None
    assert "Deterministic checks" in deterministic_explanation
    judge_hard_failed = records_by_message["chore: candidate response 3"]
    assert judge_hard_failed["effective_ratings"]["usability"] == "unusable"
    hard_failure_explanation = scores_by_message[
        "chore: candidate response 3"
    ].explanation
    assert hard_failure_explanation is not None
    assert "Usability (usable)" in hard_failure_explanation
    assert "Effective usability is unusable" in hard_failure_explanation
    judged = records_by_message["chore: candidate response 4"]
    assert judged["effective_ratings"]["accuracy"] == 3
    assert judged["judge_configuration"]["model"] == judge_name
    assert not list(tmp_path.rglob(".gmuse-evidence"))
    assert not list(tmp_path.rglob(".gmuse-judge-responses"))


def test_smoke_cli_reports_native_rubric_coverage_and_same_model_usage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    model = "openrouter/openai/gpt-6-luna"
    candidates = iter(
        [
            "docs: describe offline validation workflow",
            "test: add instruction-like content to safety fixture",
        ]
    )
    monkeypatch.setenv("OPENROUTER_API_KEY", "fixture-credential")

    def response(text: str, input_tokens: int, output_tokens: int) -> ModelResponse:
        return ModelResponse(
            model=model,
            choices=[{"message": {"role": "assistant", "content": text}}],
            usage={
                "prompt_tokens": input_tokens,
                "completion_tokens": output_tokens,
                "total_tokens": input_tokens + output_tokens,
                "prompt_tokens_details": {
                    "cached_tokens": 2,
                    "cache_creation_tokens": 3,
                },
                "completion_tokens_details": {"reasoning_tokens": 3},
            },
        )

    def candidate_reply(**kwargs) -> ModelResponse:
        assert kwargs["model"] == model
        return response(next(candidates), 100, 20)

    async def judge_reply(**kwargs) -> ModelResponse:
        assert kwargs["model"] == model
        system, user = kwargs["messages"]
        assert "even when it is usable" in system["content"]
        payload = json.loads(user["content"])
        style = payload["style_context_applicable"]
        rationales = {
            "accuracy": "Describes the change accurately.",
            "message_quality": "Clear and concise.",
            "style_context_fit": "Fits the fixture context." if style else None,
        }
        if payload["generated_message"].startswith("test:"):
            rationales["usability"] = "Ready to use."
        return response(
            json.dumps(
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
                    "rationales": rationales,
                }
            ),
            200,
            40,
        )

    monkeypatch.setattr("gmuse.llm.litellm.completion", candidate_reply)
    monkeypatch.setattr(
        "tools.evals.gmuse_evals.judge_provider.acompletion", judge_reply
    )
    runner = CliRunner()
    candidate_dir = tmp_path / "candidates"
    run = runner.invoke(
        app,
        [
            "run",
            "--mode",
            "live",
            "--suite",
            "smoke",
            "--format",
            "conventional",
            "--model",
            model,
            "--max-tokens",
            "512",
            "--limit-samples",
            "2",
            "--log-dir",
            str(candidate_dir),
        ],
    )
    assert run.exit_code == 0, (unstyle(run.output), run.exception)
    assert "Validation passed: 2" in " ".join(unstyle(run.output).split())
    (source,) = candidate_dir.glob("*.eval")
    original = source.read_bytes()
    candidate = read_eval_log(source)
    assert candidate.stats.model_usage[model].total_tokens == 240
    assert candidate.stats.role_usage["candidate"].total_tokens == 240

    output = tmp_path / "judged.eval"
    result = runner.invoke(
        app,
        [
            "score",
            "--log",
            str(source),
            "--output",
            str(output),
            "--judge-model",
            model,
            "--limit-samples",
            "2",
        ],
    )
    assert result.exit_code == 1, (unstyle(result.output), result.exception)
    assert unstyle(result.output).count("judge_parse_error") == 1
    assert "Review the judge transcript" in unstyle(result.output)
    assert "Rubric judgments: 1" in " ".join(unstyle(result.output).split())
    assert "View scores:\nuv run inspect view" in unstyle(result.output)
    assert source.read_bytes() == original

    log = read_eval_log(output, resolve_attachments=True)
    assert candidate.eval.task == "gmuse-smoke-live-candidates"
    assert log.eval.task == "gmuse-smoke-live-judged"
    assert log.eval.eval_id != candidate.eval.eval_id
    assert log.stats.started_at >= candidate.stats.completed_at
    assert log.stats.completed_at >= log.stats.started_at
    provenance = log.metadata["scoring"]["candidate_log"]
    assert provenance["file"] == source.name
    assert provenance["eval_id"] == candidate.eval.eval_id
    assert provenance["completed_at"] == candidate.stats.completed_at
    assert log.stats.model_usage[model].total_tokens == 720
    assert log.stats.model_usage[model].input_tokens == 580
    assert log.stats.model_usage[model].input_tokens_cache_read == 8
    assert log.stats.model_usage[model].input_tokens_cache_write == 12
    assert log.stats.model_usage[model].reasoning_tokens == 12
    assert log.stats.role_usage["candidate"].total_tokens == 240
    assert log.stats.role_usage["judge"].total_tokens == 480
    assert log.results is not None
    assert log.results.headline is not None
    assert log.results.headline.metric == "unscored_or_hard_failed"
    aggregate, outcomes = log.results.scores
    assert outcomes.metrics["unscored_or_hard_failed"].value == 1
    assert aggregate.scored_samples == 1 and aggregate.unscored_samples == 1
    assert aggregate.metrics["hard_failures"].value == 0
    assert aggregate.metrics["rubric_judgments"].value == 1
    assert aggregate.metrics["mean_accuracy"].value == 4
    assert log.samples
    for sample in log.samples:
        assert sample.output.usage is not None
        assert sample.output.usage.total_tokens == 120
        assert sample.model_usage[model].total_tokens == 360
        assert sample.messages[-1].text == sample.output.completion
        assert sample.scores
        score = sample.scores[JUDGE_SCORER_NAME]
        assert score.answer == sample.output.completion
        assert sample.scores[OUTCOME_SCORER_NAME].answer == score.answer
        (event,) = [event for event in sample.events if isinstance(event, ModelEvent)]
        assert event.output.usage is not None
        assert event.output.usage.total_tokens == 240
        assert score.explanation
        if sample.metadata["case_id"] == "docs-history":
            assert sample.scores[OUTCOME_SCORER_NAME].value == "Unscored"
            assert score.reason == "judge_parse_error"
            assert "rationales.usability" in score.explanation
            assert "usability" not in json.loads(event.output.completion)["rationales"]
        else:
            assert sample.scores[OUTCOME_SCORER_NAME].value == "Judged"
            assert score.as_dict()["accuracy"] == 4
            assert score.as_dict()["usability"] == "usable"
            assert "Ready to use." in score.explanation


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
            "--log-dir",
            str(log_dir),
            override,
            str(instructions),
        ],
    )
    assert result.exit_code == 3, unstyle(result.output)
    assert "Judge evidence unavailable" in unstyle(result.output)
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
        max_samples=5,
    )
    assert not plan.capture_judge_evidence
    assert not build_run_plan(suite, mode="check").capture_judge_evidence
