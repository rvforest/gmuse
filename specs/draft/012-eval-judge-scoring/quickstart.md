# Eval scoring quickstart

Run `uv run python -m tools.evals.gmuse_evals run --mode check --suite smoke`
to verify the maintainer eval pipeline locally. Score the resulting candidate
log with `score --log <candidate-log>.eval --output <scored-log>.eval` to see
deterministic checks and unscored reasons in Inspect.

For a bounded model comparison on curated synthetic fixtures, follow the
[maintainer guide](../../../docs/source/development/contributing.md#compare-candidates-with-a-rubric-judge).
Use the same case and format for each configuration and the same blinded
rubric judge. The candidate log retains the original outputs, so changing
judges requires only another scoring run with a new output path.
