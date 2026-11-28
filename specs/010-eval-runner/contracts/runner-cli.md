# Tool Contract: Eval Runner

Run the maintainer harness with `python -m tools.evals.gmuse_evals run`.
The command validates the selected suite, reconstructs temporary Git fixtures,
and invokes the production generation and validation path in an Inspect task.

| Input | Behavior |
|-------|----------|
| `--mode check` | Uses deterministic local responses and makes zero provider calls. |
| `--mode live` | Uses the selected candidate models and requires a sample cap. |
| `--model` | Repeatable model ID for live generation. |
| `--limit-samples` | Positive upper bound on the full case, format, and model selection. |
| `--suite` | Suite ID, defaulting to `smoke`. |
| `--evals-dir` | Asset root, defaulting to `evals`. |
| `--log-dir` | Local Inspect log directory, defaulting to `.gmuse-evals/inspect/`. |
| `--max-tokens` | Token limit for each generation response. |
| `--capture-judge-evidence` | Save the diff and effective context for curated synthetic fixtures. |
| `--preserve-debug` | Save temporary repositories and raw generation prompts for debugging. |
| `--strict-composition` | Treat advisory suite composition shortfalls as validation failures. |

Generation overrides are listed in `run --help` and recorded in the Inspect
sample metadata. Suite validation and the sample cap are checked before
execution. Each run creates a separate log, including when a directory already
contains logs. Inspect records generation failures separately from validation
failures. Samples run serially because fixture execution changes the working
directory.

See the [runner quickstart](../quickstart.md) for commands and log inspection.
