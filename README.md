<!-- markdownlint-disable MD033 MD041 -->
<div align="left">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/rvforest/gmuse/main/docs/source/_static/logo/gmuse-logo-w-text-dark.png" width="250">
<img alt="gmuse Logo" src="https://raw.githubusercontent.com/rvforest/gmuse/main/docs/source/_static/logo/gmuse-logo-w-text-light.png" width="250">
  </picture>
</div>

# gmuse

[![GitHub](https://img.shields.io/badge/GitHub-rvforest%2Fgmuse-blue?logo=github)](https://github.com/rvforest/gmuse)
[![Read the Docs](https://img.shields.io/readthedocs/gmuse)](https://gmuse.readthedocs.io)

[![Checks](https://img.shields.io/github/check-runs/rvforest/gmuse/main)](https://github.com/rvforest/gmuse/actions/workflows/run-checks.yaml?query=branch%3Amain)
[![codecov](https://codecov.io/gh/rvforest/gmuse/graph/badge.svg?token=JXB4LR2241)](https://codecov.io/gh/rvforest/gmuse)

[![PyPI](https://img.shields.io/pypi/v/gmuse.svg)](https://pypi.org/project/gmuse/)
[![Python Versions](https://img.shields.io/pypi/pyversions/gmuse.svg)](https://pypi.org/project/gmuse/)

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](https://opensource.org/licenses/MIT)

AI generated git commit messages in the shell using LLMs.

## Highlights

- **AI-powered shell completions (zsh)** — context-aware suggestions for `git commit -m` that help you generate commit messages faster.
- **Fast, configurable message generation** — generate high‑quality commit messages via the CLI with customizable prompts, models, and provider settings.

## Quickstart

1. Install gmuse (see Installation below).
2. Set credentials for your provider:
  - Interactive setup: `gmuse auth set OPENAI_API_KEY`
  - Non-interactive environments (CI, containers, automation): export environment variables (for example `OPENAI_API_KEY`)
3. Load completions: `eval "$(gmuse git-completions zsh)"`
4. Stage changes: `git add .`
5. Test: `git commit -m <TAB>` — gmuse will suggest a message; confirm to use it.
6. Alternatively, generate a commit message directly: `gmuse msg`
7. Preview the prompt without calling LLM: `gmuse msg --dry-run`

See [Completions docs](https://gmuse.readthedocs.io/en/latest/how_to/completions.html) for configuration and how to persist the completion across sessions.

## Installation

```bash
# Basic installation
pip install gmuse

# With clipboard support
pip install gmuse[clipboard]
```

## Provider Setup

gmuse supports 100+ LLM providers via LiteLLM.

Interactive setup (stores credentials in your OS keyring):

```bash
gmuse auth set OPENAI_API_KEY
gmuse auth status
```

Auth command details: https://gmuse.readthedocs.io/en/latest/reference/cli.html#gmuse-auth

Non-interactive environments (CI, containers, automation):

```bash
export OPENAI_API_KEY="sk-..."          # For OpenAI
export ANTHROPIC_API_KEY="sk-ant-..."  # For Anthropic
export GOOGLE_API_KEY="..."             # For Google
# Or configure in ~/.config/gmuse/config.toml
```

Provider selection is auto-detected from credentials (environment variables first, then keyring when env values are unset or blank).

Default model choices (cost-efficient variants):

- `openai`: `openai/gpt-6-luna`
- `anthropic`: `anthropic/claude-haiku-5-5`
- `gemini`: `gemini/gemini-3.5-flash-lite`

These defaults are chosen to prioritize lower cost and latency for short, high-throughput tasks like commit-message generation. You can override via `GMUSE_MODEL` env var or the `--model` CLI option.

Azure requires an explicit deployment name, for example `gmuse config set model 'azure/my-deployment'`. The former `gpt-4o-mini` Azure default has been removed; users relying on it must configure `azure/gpt-4o-mini` explicitly.

If you use Cohere, specify a model using `--model`, `GMUSE_MODEL`, or the `model` setting in `config.toml`.

## Zsh completions

Generate a Zsh completion script that provides AI-powered commit message
suggestions for `git commit -m`.

Quick install:

```bash
# Add to your ~/.zshrc so the completion is loaded on shell startup
eval "$(gmuse git-completions zsh)"
```

Configuration:

- `GMUSE_COMPLETIONS_ENABLED` (default `true`) — enable/disable completions
- `GMUSE_COMPLETIONS_TIMEOUT` (default `3.0`) — generation timeout in seconds
- `GMUSE_COMPLETIONS_CACHE_TTL` (default `30`) — cache TTL in seconds

See the documentation for details: https://gmuse.readthedocs.io/en/latest/how_to/completions.html
