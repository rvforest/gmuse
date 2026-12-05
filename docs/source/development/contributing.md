# Contributing

Thank you for your interest in contributing to gmuse! This guide outlines project-specific requirements and workflows.

## Setting Up Your Development Environment

### Prerequisites

- Python 3.11 or higher
- Git
- A GitHub account

We assume you are familiar with basic git workflows (forking, cloning, branching, committing, pushing, and pull requests). For a refresher, see [GitHub's documentation](https://docs.github.com/en/get-started/start-your-journey).

### Fork and Clone the Repository

- Fork the repository on GitHub.
- Clone your fork to your local machine.
- Add the original repository as an upstream remote.

### Create a Development Environment

1. Download and install uv. See the [uv installation guide](https://docs.astral.sh/uv/getting-started/installation/) for instructions.
2. Create and activate a virtual environment and install project and dev dependencies:

   ```bash
   uv sync
   ```

   This sets up a virtual environment, installs the required dependencies, and configures nox for running tests and other tasks.

## Development Workflow

- Create a new branch for your feature or bugfix.
- Make your changes and add tests.
- Ensure all tests pass:

    ```bash
    uv run nox -s test
    ```

- Check code quality:

   ```bash
   uv run nox -s lint
   ```

- Commit and push your changes to your fork.
- Open a pull request on GitHub and fill out the pull request template.

## Coding Standards

### Code Style

We use [Ruff](https://docs.astral.sh/ruff/) for both code formatting (Black-compatible rules) and linting.
Format your code with:

```bash
uv run nox -s format
```

Check for linting issues with:

```bash
uv run nox -s lint
```

To check formatting without making changes:

```bash
uv run nox -s format -- --check
```

To run all linting and formatting checks:

```bash
uv run nox -s check
```

### Type Hints

Use type hints throughout the codebase. Example:

```python
def example_function(param1: str, param2: int) -> bool:
    """Example function with type hints."""
    return len(param1) > param2
```

### Documentation

All public functions, classes, and methods should have docstrings following the [Google style](https://google.github.io/styleguide/pyguide.html#38-comments-and-docstrings):

```python
def example_function(param1: str, param2: int) -> bool:
    """Example function with Google style docstring.

    Args:
        param1: Description of param1
        param2: Description of param2

    Returns:
        Description of return value

    Raises:
        ValueError: When param1 is empty
    """
    if not param1:
        raise ValueError("param1 cannot be empty")
    return len(param1) > param2
```

## Pre-commit Hooks

We optionally support [pre-commit](https://pre-commit.com/) hooks to help catch formatting and linting issues before you commit.
To enable pre-commit hooks locally, install pre-commit and run:

```bash
uv run pre-commit install
```

This installs both the `pre-commit` and `pre-push` hook types.
If you already have hooks installed from an older clone, add the pre-push hook with:

```bash
uv run pre-commit install --hook-type pre-push
```

The commit hooks run linting and formatting on staged files.
The pre-push hook runs `nox -s diff-coverage` so a push is blocked when changed lines are under the Codecov patch target (90%).
The hook is skipped in CI, where Codecov is the patch-coverage gate.
Use of pre-commit is optional; the GitHub Actions workflow is the final gatekeeper for code quality. All code must pass the checks enforced by CI before it is accepted, regardless of local pre-commit usage.

## Dependency Updates

`.github/dependabot.yml` only schedules monthly version updates, and for Python packages it only refreshes `uv.lock` within the ranges in `pyproject.toml`.
Security fixes come from a repository setting instead, so turn on **Dependabot alerts** and **Dependabot security updates** in the repository's Settings > Advanced Security.

## GitHub Actions

We use [GitHub Actions](https://docs.github.com/en/actions) for continuous integration (CI).
All pull requests and pushes trigger automated workflows that check code formatting, linting, and run the test suite.
Your code must pass all required checks before it can be merged.

The main checks include:

- Code formatting and linting (using Ruff and pre-commit)
- Running the test suite

You can view the status of these checks on your pull request page under the "Checks" tab.

## Testing

### Maintainer-only eval fixtures

The offline eval foundation lives under `tools/evals/` and `evals/`; it is not
part of the public `gmuse` CLI. After changing a fixture, scoring profile,
rubric, case, or suite, validate it without provider credentials:

```bash
uv run python -m tools.evals.gmuse_evals validate --suite smoke
```

Use `--suite core` for the curated superset and `--strict-composition` when
advisory composition-goal shortfalls should fail the command. The report keeps
validation status and errors separate from a counted `Suite composition` section
covering Changes, Output formats, Context variations, Safety scenarios, and
Fixture sources. A case can contribute to multiple entries, such as one entry
for each supported output format.

Validation reconstructs a temporary Git repository, applies and stages the
complete patch, and compares the exact staged-diff digest and changed paths. It
makes no model, judge, or network calls.

Real and adapted fixtures record source-license evidence separately from
maintainer redistribution review; this metadata check is not legal approval.
Put one asset in each TOML file. All asset documents use schema `1.0`; supported SPDX expressions, absolute
HTTP(S) source/commit URLs, and `LicenseRef-*` values are checked during
validation. License evidence paths must be safe and repository-relative. Safety
fixtures must identify both an injection pattern and a location, and mark any
secret-like test values fake or nonfunctional. Rubrics use the shared
`commit-message-v1` profile's named 1–4 anchors, categorical usability labels,
independently assessable criteria, and objective gates. Deterministic gates are
limited to production validation, applicable length, known fake-secret leakage,
and configured literal injection markers; semantic instruction obedience is
reserved for later judge scoring. Selected-graph errors are aggregated, and
temporary repositories discard inherited Git configuration and Git-specific
environment behavior. See `specs/009-eval-fixtures-and-suites/quickstart.md`
for provenance, rubric, digest-failure, and suite-scoped loading examples.

### Writing Tests

We use [pytest](https://docs.pytest.org/) for testing. Place your tests in the `tests/` directory, mirroring the structure of the `src/` directory.

### Running Tests

Run the test suite with:

```bash
uv run nox -s test
```

Or run specific tests with:

```bash
uv run pytest tests/test_some_module.py
```

### Test Coverage

Check coverage with:

```bash
uv run nox -s coverage
```

To check coverage of the current diff against `origin/main` (the same 90% patch target Codecov uses):

```bash
uv run nox -s diff-coverage
```

For a stacked PR, set `DIFF_COVER_COMPARE_BRANCH` (for example
`DIFF_COVER_COMPARE_BRANCH=origin/other-branch uv run nox -s diff-coverage`).
Arguments after `--` are forwarded to pytest.
The session is skipped when `CI` is set; Codecov is the patch-coverage gate in CI.

## Building and Previewing Documentation

### Building Documentation

Build the documentation locally with:

```bash
uv run nox -s docs
```

The built documentation will be in the `docs/build/html/` directory.

### Previewing Documentation

You can preview the documentation by opening `docs/build/html/index.html` in your browser or by running:

```bash
python -m http.server -d docs/build/html
```

Or preview live docs by running:

```bash
uv run nox -s livedocs
```

Then visit `http://localhost:8000` in your browser.

## Spell Checking Documentation

All Markdown documentation files (`.md`) in the `docs/` directory are automatically spell checked using [cspell](https://cspell.org/) as part of the pre-commit hooks and continuous integration process. This helps ensure that the documentation is clear and free of typographical errors.

**Note:** Only Markdown documentation files are spell checked. Source code files (e.g., `.py`) are not checked for spelling errors.

If you encounter a false positive (a word flagged as a typo that is actually correct, such as a technical term, acronym, or project-specific word), you can add it to the shared `cspell.json` configuration file in the project root. This file contains a list of allowed custom words for the project. To add a new word:

1. Open `cspell.json` in the project root.
2. Add your word to the `"words"` array, keeping the list in alphabetical order if possible.
3. Commit the change along with your documentation update.

Example:

```json
{
  "version": "0.2",
  "words": [
    "apidocs",
    "autodoc",
    "yournewword"  // Add your word here
  ]
}
```

This ensures that the word will not be flagged as a typo in future documentation builds or pre-commit checks.

**Tip for VS Code users:**

If you use the CSpell extension in VS Code, you can quickly add a flagged word to the project's `cspell.json` using the Quick Fix menu:

1. Hover over the underlined word flagged as a spelling error in your Markdown file.
2. Click the lightbulb icon, right-click and select "Quick Fix...", or press Ctrl+. (Windows/Linux) or Cmd+. (Mac) to open the Quick Fix menu.
3. Choose "Add to cspell.json" from the menu.
4. The word will be automatically added to the `words` array in `cspell.json` in your project root.

Do **not** choose "Add to workspace settings" or "Add to user settings" as this will not update the project's shared configuration file.

## Getting Help

If you need help with contributing to gmuse, you can:

- Open an issue on GitHub
- Reach out to the maintainers
- Join our community discussions

Thank you for contributing to gmuse!

# Maintainer eval runner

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

### Eval failure handling

The runner checks arguments, selected assets, output permissions, and live model
credentials before starting Inspect. Credential checks use the same environment
and system keyring resolver as production generation. They do not contact the
provider, so rejected or expired credentials are detected during execution.
Preflight failures print remediation and create no `.eval` log.

Once execution starts, logs retain successful candidates and partial scoring
results. Runtime failures appear in Inspect's native Errors view; judge failures
also retain an unscored rubric record. Terminal diagnostics identify affected
models or samples and group repeated causes. Provider exception bodies are
replaced with classified guidance to keep credentials out of diagnostics.

Authentication, rate limits, connection failures, and provider outages stop
further requests to that model for the current run. Other candidate models
continue. A reconstruction failure skips later entries sharing that fixture.
Timeouts, context limits, empty responses, and malformed judge responses affect
one sample, so independent samples continue. Judging serializes requests to
avoid repeating a known shared failure. There are no automatic retries; rerun
after addressing the reported cause. Native errors for skipped entries explain
why no request was made.

The `run` and `score` commands use these exit codes:

| Code | Meaning |
| --- | --- |
| 0 | Completed successfully, with no reported validation or hard quality failure. |
| 1 | Runtime operational failure or incomplete execution, including partial completion. Saved logs and successful results remain available. |
| 2 | Invalid arguments or local setup failure before execution. |
| 3 | Completed with candidate validation failures or scored hard quality failures. |
| 4 | Scoring completed with unscored samples unrelated to a runtime operational failure, such as missing legacy metadata. |

Operational failures take precedence over unscored samples and quality failures;
unscored samples take precedence over quality failures. Soft rubric ratings
remain in the scored log and do not impose an implicit quality threshold.
