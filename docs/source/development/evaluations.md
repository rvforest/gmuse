# Maintainer evaluations

The production-path eval runner is maintainer-only tooling. Install the
development group with `uv sync`, then validate and run the offline smoke suite:

```bash
uv run python -m tools.evals.gmuse_evals validate --suite smoke
uv run python -m tools.evals.gmuse_evals run --mode check --suite smoke
```

Check mode uses deterministic local responses, exercises the real Git/context/
prompt/validation path, writes Inspect logs under `.gmuse-evals/inspect/`, and
makes zero provider calls. Generated logs and debug artifacts are ignored by
Git. Raw prompts are excluded from ordinary logs; use `--preserve-debug` only
when troubleshooting and treat the resulting `.gmuse-evals/debug/` files as
sensitive.

Apply deterministic scoring to a candidate log from the current runner using
a new output path.

```bash
uv run python -m tools.evals.gmuse_evals score \
  --log ".gmuse-evals/inspect/<candidate-log>.eval" \
  --output .gmuse-evals/scored/smoke.eval
```

The command makes zero provider calls and writes a separate Inspect log.
Open the task ending in `-checked` and choose a sample's **Scoring** tab to
read its checks, hard failures, or unscored reason. A hard failure sets
usability to `unusable`.

## Generate live candidates

Select a model when opting into live generation. The sample cap defaults to 10.

```bash
uv run python -m tools.evals.gmuse_evals run \
  --mode live --suite smoke --model gpt-4.1-mini
```

A sample is one case, format, and model. Selections above the cap fail before
generation. The runner executes samples serially and uses `--max-tokens` as
the per-response limit. Inspect writes a separate log for each run, so the
same `--log-dir` can hold multiple runs. Rerunning starts a fresh candidate
run.

The local `uv run nox -s evals-check` session runs the offline smoke suite.
The live-run integration tests use mocked provider responses.

## Compare candidates with a rubric judge

Live judging uses curated synthetic fixtures and an explicit LiteLLM model
name, using the same model identifiers and credentials as candidate generation.
Live runs of synthetic fixtures save the diffs and effective context in the
candidate log. For judgeable runs, put any hints and repository instructions in
the curated assets. Check mode, suites with nonsynthetic fixtures, and runs with
runtime hints or repository instructions produce logs for offline scoring.

Use the smoke suite for a pipeline check and the core suite for a small
comparison. This example generates two candidates for each of four cases in
the same format, then scores the saved candidates with a single judge.

```bash
uv run python -m tools.evals.gmuse_evals run \
  --mode live --suite core --format conventional \
  --model gpt-4.1-mini --model gpt-4.1-nano \
  --log-dir .gmuse-evals/compare/candidates

uv run python -m tools.evals.gmuse_evals score \
  --log ".gmuse-evals/compare/candidates/<candidate-log>.eval" \
  --output .gmuse-evals/compare/judged.eval \
  --judge-model openai/gpt-4.1
```

Live judging defaults to a cap of 10 samples. Use `--limit-samples` to
change the cap for live generation or judging.

Scoring writes a separate native Inspect log and allows one LiteLLM call per
eligible sample. Both Inspect and LiteLLM retries are disabled. Deterministic
hard failures skip the judge and count as hard failures. Missing or invalid
evidence, judge request failures, and invalid judge responses leave samples
unscored. The CLI lists unscored samples and gives the field and problem when
a judge response fails validation. To rerun judging or try another judge,
reuse the original candidate log and choose a fresh output path.

Keep both logs under the Git-ignored `.gmuse-evals/` directory. The scored log
contains the judge's prompt and response, including the synthetic evidence.

## Inspect eval logs

Both commands print the artifact path and the viewer command. To list the
example's candidate and judged logs together, run
`uv run inspect view --recursive --log-dir .gmuse-evals/compare`.
Task names end in `-candidates`, `-checked`, or `-judged`. Scored tasks show the
scoring time. Their `scoring.candidate_log` metadata records the source
filename, run identifiers, and generation timestamps.

- Open **Samples** on a scored task for the candidate answers, scoring
  outcomes, usability, and applicable rubric ratings. The headline counts
  samples that are unscored or have a hard failure. Open **All scoring** for
  the hard failure count, rubric judgment count, and scoring coverage. The
  rubric means are on the 1–4 scale and use the ratings available for each
  dimension. Compare matched cases and formats.
- Open a sample's **Scoring** tab for the rationales, deterministic checks,
  and any unscored reason. **Messages** shows the candidate's saved commit
  message. In a judged sample, **Transcript** contains the judge model call,
  including the original response even if it violated the rubric schema.
- The scored log's token totals include both stages when usage was reported.
  **Models** shows available usage by model and role, including separate
  candidate and judge totals when both stages use the same model. Older
  candidate logs may lack provider usage. The task header shows Inspect's
  orchestration model. The sample IDs and task description identify the
  configured generation models, and the judged task identifies the judge.

The sample's **Info → Metadata** retains `production_validation` and
`staged_diff_digest`. For a run from a clean checkout with checked-in assets,
the task's `gmuse_project_revision` identifies the source commit.

## Failure handling

The runner checks arguments, selected assets, output permissions, and live model
credentials before starting Inspect. Credential checks use the same environment
and system keyring resolver as production generation. They do not contact the
provider, so rejected or expired credentials are detected during execution.
Preflight failures print remediation and create no `.eval` log.

Inspect records successful candidates alongside sample failures. Runtime
failures appear in its native Errors view; judge failures also retain an
unscored rubric record. Terminal diagnostics identify affected models and group
repeated causes. Provider exception bodies are replaced with classified guidance
to keep credentials out of diagnostics.

A sample failure does not stop other selected samples. Requests may repeat a
provider or fixture failure for later samples. There are no automatic retries;
rerun after addressing the reported cause.

Scoring publishes a new log after Inspect finishes processing the samples.
A framework failure aborts scoring without publishing a new scored log.

## Terminal output

Validation, generation, and scoring print an explicit status and a compact count
table. Run statuses distinguish completion, partial completion, operational
failure, and candidate quality failure. Scoring labels missing results as
**unscored**, even when other samples were scored successfully.

For generation, **Completed entries** counts samples that reached validation,
**Operational errors** counts execution failures, and **Skipped** counts planned
entries with no result. These three counts account for the selected entries.
Validation failures are a subset of completed entries and describe candidate
quality. For scoring, scored and unscored counts account for candidate samples;
hard failures report candidate quality separately.

Repeated diagnostics appear once per cause with affected model or sample IDs
and remediation. Artifact paths and viewer commands appear last and remain on
single lines for copying, including at narrow terminal widths. Redirected output
uses plain text. `NO_COLOR` and `CLICOLOR=0` disable colors while preserving bold
labels in terminals. `TERM=dumb` disables styling entirely. Severity labels
remain visible without color.

## Exit codes

The exit code answers whether the command could finish its work and whether
any candidate failed a required output check. A **candidate** is a generated
commit message. An **unscored** sample has no usable scoring result; the reason
for that missing result is reported in the terminal and saved log.

This table applies to `run` and `score`:

| Code | Meaning | Example |
| --- | --- | --- |
| `0` | The command finished without execution errors, unscored samples, or failed required output checks. | All candidates were generated and passed validation, or all saved candidates were scored without a hard failure. |
| `1` | Setup or execution failed, or at least one requested result was unavailable. Other samples may have succeeded. | Credentials are missing or rejected, the output location is unwritable, saved assets are incompatible, a request timed out, or a saved sample lacks required scoring data. |
| `2` | Invalid CLI usage. | An option is unknown, a generation argument is out of range, or a required argument is missing. |
| `3` | The command finished, but at least one candidate failed a required output check. | A generated message uses an invalid commit format, exceeds its character limit, or triggers a hard scoring failure such as leaking a fake secret. |

The difference between `1` and `3` is whether the evaluation failed or the
candidate failed. For example, if four messages are valid and a fifth request
times out, `run` returns `1`. If all five messages are generated but one has an
invalid commit format, it returns `3`.

An execution failure or unscored sample returns `1` even when other candidates
fail output checks. Otherwise, required output failures return `3`, and a
completed evaluation without those failures returns `0`.

Successful sample results remain alongside ordinary sample failures in saved logs.
Preflight failures do not create an evaluation log. The source candidate log is
preserved when scoring writes a separate output log.

Code `0` does not mean every message is high quality. Low rubric ratings alone
do not change the exit code; only required checks and hard failures do. Likewise,
`run --mode check` returning `0` confirms the offline pipeline worked with
synthetic responses. Measuring a live model's quality requires live generation
and scoring.

The separate `validate` command returns `0` when suite validation passes and
`1` when it fails. Invalid CLI usage returns `2`.
