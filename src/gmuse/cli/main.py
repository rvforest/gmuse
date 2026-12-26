"""CLI interface for gmuse.

This module provides the command-line interface using Typer. It handles:

- Argument parsing and validation
- Configuration loading and merging
- Error handling and user feedback
- Clipboard operations

Commands:
    msg: Generate a commit message from staged changes.
    info: Display resolved configuration for debugging.
    auth: Manage secure API credentials.
    git-completions: Shell completion utilities.
    git-completions-run: Runtime helper for shell completions.

Example:
    >>> # From command line:
    >>> # gmuse commit --hint "security fix"
"""

import os
import subprocess
import sys
from typing import Any, Optional

# Handle debug logging for completion runtime
# The zsh completion script redirects stderr to stdout (2>&1) to capture errors,
# which would mix debug logs with JSON output and break parsing.
# Solution: Debug logging for completions only works if log_file is configured via GMUSE_LOG_FILE.
# Otherwise, debug output is suppressed to prevent JSON pollution.
if "git-completions-run" in " ".join(sys.argv) and not os.getenv("GMUSE_LOG_FILE"):
    # No log file configured - suppress debug to keep JSON clean
    if "GMUSE_DEBUG" in os.environ:
        del os.environ["GMUSE_DEBUG"]
    if "GMUSE_LOG_LEVEL" in os.environ:
        del os.environ["GMUSE_LOG_LEVEL"]

import typer

from gmuse import __version__  # noqa: E402
from gmuse.config import DEFAULT_MAX_TOKENS, ConfigDict
from gmuse.exceptions import (
    ConfigError,
    InvalidMessageError,
    LLMError,
    NoStagedChangesError,
    NotAGitRepositoryError,
)
from gmuse.cli.config_resolution import resolve_config
from gmuse.commit import generate_message, gather_context
from gmuse.logging import get_logger
from gmuse.prompts import build_prompt
from gmuse.cli.auth import auth_app
from gmuse.cli.completions import completions_app, completions_run_command
from gmuse.cli.config import config_app
from gmuse.cli.commit_session import run_commit_session

logger = get_logger(__name__)

_MAX_TOKENS_HELP = (
    f"Provider generation budget in tokens (default: {DEFAULT_MAX_TOKENS})"
)

# =============================================================================
# CLI Application Setup
# =============================================================================

app = typer.Typer(
    help="gmuse: AI generated commit messages.",
    no_args_is_help=True,
)

# Register git-completions subcommand group
app.add_typer(completions_app, name="git-completions")

# Register config subcommand group
app.add_typer(config_app, name="config")

# Register auth subcommand group
app.add_typer(auth_app, name="auth")

# Register git-completions-run as a top-level command
app.command(name="git-completions-run")(completions_run_command)


# -----------------------------------------------------------------------------
# Callbacks
# -----------------------------------------------------------------------------


def version_callback(value: bool) -> None:
    """Show version and exit.

    Args:
        value: True if --version flag was passed.

    Raises:
        typer.Exit: Always exits after printing version.
    """
    if value:
        print(__version__)
        raise typer.Exit()


@app.callback()
def main(
    version: bool = typer.Option(
        None,
        "--version",
        help="Show the version and exit.",
        is_eager=True,
        callback=version_callback,
    ),
) -> None:
    """gmuse: AI generated commit messages.

    Generate commit messages from staged changes using AI.

    Use 'gmuse commit' to generate, review, and create a commit from staged changes.
    Use 'gmuse generate' when you need stdout-only output for scripts.

    Examples:
        gmuse commit                        # Review and commit
        gmuse commit --edit                 # Generate, edit, and commit
        gmuse commit --yes                  # Generate and commit immediately
        gmuse generate                      # Print message only
        gmuse generate --format conventional  # Conventional commits
        gmuse info                          # Show configuration

    For more information, visit: https://gmuse.readthedocs.io
    """
    pass


# -----------------------------------------------------------------------------
# Commands
# -----------------------------------------------------------------------------


@app.command()
def info() -> None:
    """Print resolved LLM configuration and environment values for debugging.

    Useful for diagnosing provider selection and which credentials are being used.
    """
    config = resolve_config(tolerate_load_errors=True)

    provider = None
    try:
        from gmuse.llm import detect_provider

        provider = detect_provider()
    except Exception:
        provider = None

    typer.echo(f"Resolved model: {config.get('model')}")
    typer.echo(f"Detected provider heuristics: {provider}")

    typer.echo("Environment vars:")
    typer.echo(f"  OPENAI_API_KEY set: {'OPENAI_API_KEY' in os.environ}")
    typer.echo(f"  ANTHROPIC_API_KEY set: {'ANTHROPIC_API_KEY' in os.environ}")
    typer.echo(f"  GEMINI_API_KEY set: {'GEMINI_API_KEY' in os.environ}")
    typer.echo(f"  GOOGLE_API_KEY set: {'GOOGLE_API_KEY' in os.environ}")
    typer.echo(f"  GMUSE_MODEL env var: {os.getenv('GMUSE_MODEL')}")
    typer.echo(f"  GMUSE_TIMEOUT env var: {os.getenv('GMUSE_TIMEOUT')}")


@app.command(name="generate")
def generate(
    hint: Optional[str] = typer.Option(
        None,
        "--hint",
        help="Additional guidance for message generation (e.g., 'emphasize security')",
    ),
    model: Optional[str] = typer.Option(
        None,
        "--model",
        "-m",
        help="LLM model to use (e.g., 'gpt-4', 'claude-3-opus')",
    ),
    format: Optional[str] = typer.Option(
        None,
        "--format",
        "-f",
        help="Message format: 'freeform' (default), 'conventional', or 'gitmoji'",
    ),
    history_depth: Optional[int] = typer.Option(
        None,
        "--history-depth",
        help="Number of recent commits to use for style context (0-50)",
    ),
    temperature: Optional[float] = typer.Option(
        None,
        "--temperature",
        help="LLM sampling temperature (0.0-2.0, default: 0.7)",
    ),
    max_tokens: Optional[int] = typer.Option(
        None,
        "--max-tokens",
        help=_MAX_TOKENS_HELP,
    ),
    max_diff_bytes: Optional[int] = typer.Option(
        None,
        "--max-diff-bytes",
        help="Maximum diff size in bytes before truncation (default: 20000)",
    ),
    include_branch: bool = typer.Option(
        False,
        "--include-branch",
        help="Include current branch name as context for commit message generation",
    ),
    dry_run: bool = typer.Option(
        False,
        "--dry-run",
        help="Print the assembled prompt without calling the LLM provider",
    ),
) -> None:
    """Generate a commit message from staged changes.

    This command is the raw stdout-only primitive intended for scripting and
    completion use. It prints the generated message to stdout on success.
    """
    try:
        # Load and merge configuration (clipboard/copy is intentionally not part of the raw path)
        config = _load_config(
            model=model,
            format=format,
            history_depth=history_depth,
            temperature=temperature,
            max_tokens=max_tokens,
            max_diff_bytes=max_diff_bytes,
            include_branch=include_branch,
        )

        # Gather context and generate message
        context = gather_context(
            history_depth=config.get("history_depth", 5),
            max_diff_bytes=config.get("max_diff_bytes", 20000),
            include_branch=config.get("include_branch", False),
            branch_max_length=config.get("branch_max_length", 60),
        )

        # Warn if diff was truncated
        if context.diff_was_truncated:
            typer.secho(
                "Warning: Large diff truncated to fit token limits.",
                fg=typer.colors.YELLOW,
                err=True,
            )

        # --dry-run path: build prompt and print it, then exit
        if dry_run:
            effective_format = config.get("format", "freeform")
            system_prompt, user_prompt = build_prompt(
                diff=context.diff,
                format=effective_format,
                commit_history=context.history,
                repo_instructions=context.repo_instructions,
                branch_info=context.branch_info,
                user_hint=hint,
                learning_examples=None,  # learning not implemented yet
                max_chars=config.get("max_chars"),
            )
            output = _format_dry_run_output(
                model=config.get("model"),
                format=effective_format,
                truncated=context.diff_was_truncated,
                system_prompt=system_prompt,
                user_prompt=user_prompt,
            )
            typer.echo(output)
            raise typer.Exit(code=0)

        # Generate the commit message
        result = generate_message(config=config, hint=hint, context=context)

        # Output message to stdout
        typer.echo(result.message)

    except ConfigError as e:
        _error_exit(str(e), code=1)

    except NotAGitRepositoryError as e:
        _error_exit(
            str(e),
            hint="Run this command inside a git repository.\nTo initialize a new repository: git init",
            code=1,
        )

    except NoStagedChangesError as e:
        _error_exit(
            str(e),
            hint="Stage your changes first:\n  git add <files>",
            code=1,
        )

    except LLMError as e:
        _error_exit(str(e), code=2)

    except InvalidMessageError as e:
        _error_exit(
            f"Generated message is invalid: {e}",
            hint="This is likely a temporary issue. Try again.",
            code=2,
        )

    except KeyboardInterrupt:
        typer.echo("\n\nInterrupted by user", err=True)
        raise typer.Exit(code=130)


# Backwards-compatible deprecated alias
@app.command(name="msg")
def msg(
    hint: Optional[str] = typer.Option(
        None,
        "--hint",
        help="(Deprecated) Additional guidance for message generation",
    ),
    copy: bool = typer.Option(
        False,
        "--copy",
        "-c",
        help="(Deprecated) Copy generated message to clipboard",
    ),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    format: Optional[str] = typer.Option(None, "--format", "-f"),
    history_depth: Optional[int] = typer.Option(None, "--history-depth"),
    temperature: Optional[float] = typer.Option(None, "--temperature"),
    max_tokens: Optional[int] = typer.Option(None, "--max-tokens"),
    max_diff_bytes: Optional[int] = typer.Option(None, "--max-diff-bytes"),
    include_branch: bool = typer.Option(False, "--include-branch"),
    dry_run: bool = typer.Option(False, "--dry-run"),
) -> None:
    """Deprecated alias for `gmuse generate`.

    Emits deprecation guidance to stderr while preserving stdout output so scripts
    that rely on `gmuse msg` continue to function.
    """
    if isinstance(hint, typer.models.OptionInfo):
        hint = None
    if isinstance(copy, typer.models.OptionInfo):
        copy = False
    if isinstance(model, typer.models.OptionInfo):
        model = None
    if isinstance(format, typer.models.OptionInfo):
        format = None
    if isinstance(history_depth, typer.models.OptionInfo):
        history_depth = None
    if isinstance(temperature, typer.models.OptionInfo):
        temperature = None
    if isinstance(max_tokens, typer.models.OptionInfo):
        max_tokens = None
    if isinstance(max_diff_bytes, typer.models.OptionInfo):
        max_diff_bytes = None
    if isinstance(include_branch, typer.models.OptionInfo):
        include_branch = False
    if isinstance(dry_run, typer.models.OptionInfo):
        dry_run = False

    # Emit deprecation notice on stderr
    typer.secho(
        "'gmuse msg' is deprecated and will be removed in a future release. Use 'gmuse generate' instead.",
        fg=typer.colors.YELLOW,
        err=True,
    )

    if copy:
        # Legacy clipboard behavior is deprecated — fail with migration guidance
        _error_exit(
            "Clipboard-based output is deprecated and not supported by 'gmuse generate'.",
            hint=(
                "To get a message for scripting: use 'gmuse generate'.\n"
                "To copy to clipboard manually: gmuse generate | pbcopy (mac) or xclip -sel clip (linux)"
            ),
            code=2,
        )

    # Forward to generate while preserving the legacy command's stdout contract.
    generate(
        hint=hint,
        model=model,
        format=format,
        history_depth=history_depth,
        temperature=temperature,
        max_tokens=max_tokens,
        max_diff_bytes=max_diff_bytes,
        include_branch=include_branch,
        dry_run=dry_run,
    )


@app.command(name="commit")
def commit(
    hint: Optional[str] = typer.Option(
        None,
        "--hint",
        help="Hint for message generation",
    ),
    yes: bool = typer.Option(
        False,
        "--yes",
        "-y",
        help="Non-interactive: generate and commit immediately",
    ),
    edit: bool = typer.Option(
        False,
        "--edit",
        help="Generate, open the editor with the draft, and commit",
    ),
    model: Optional[str] = typer.Option(None, "--model", "-m"),
    format: Optional[str] = typer.Option(None, "--format", "-f"),
    history_depth: Optional[int] = typer.Option(None, "--history-depth"),
    temperature: Optional[float] = typer.Option(None, "--temperature"),
    max_tokens: Optional[int] = typer.Option(None, "--max-tokens"),
    max_diff_bytes: Optional[int] = typer.Option(None, "--max-diff-bytes"),
    include_branch: bool = typer.Option(False, "--include-branch"),
) -> None:
    """Interactive commit workflow: generate, review, and create a git commit.

    In interactive terminals this opens a small review loop allowing accept/edit/regenerate/abort.
    Use --edit to skip the review prompt and open the editor immediately.
    In non-interactive scripts, use --yes to generate and commit immediately.
    """
    try:
        if yes and edit:
            _error_exit("Cannot use --yes and --edit together.", code=2)

        if not yes and not _is_interactive_terminal():
            _error_exit(
                "gmuse commit requires an interactive terminal. Use --yes for non-interactive commits or 'gmuse generate' for scripting.",
                code=2,
            )

        # Load config and gather context
        config = _load_config(
            model=model,
            format=format,
            history_depth=history_depth,
            temperature=temperature,
            max_tokens=max_tokens,
            max_diff_bytes=max_diff_bytes,
            include_branch=include_branch,
        )

        context = gather_context(
            history_depth=config.get("history_depth", 5),
            max_diff_bytes=config.get("max_diff_bytes", 20000),
            include_branch=config.get("include_branch", False),
            branch_max_length=config.get("branch_max_length", 60),
        )

        # Delegate to commit session
        run_commit_session(
            config=config,
            hint=hint,
            context=context,
            generate_fn=lambda cfg, h, ctx: generate_message(
                config=cfg, hint=h, context=ctx
            ),
            non_interactive=yes,
            edit_first=edit,
        )

    except ConfigError as e:
        _error_exit(str(e), code=1)

    except NotAGitRepositoryError as e:
        _error_exit(
            str(e),
            hint="Run this command inside a git repository.\nTo initialize a new repository: git init",
            code=1,
        )

    except NoStagedChangesError as e:
        _error_exit(
            str(e),
            hint="Stage your changes first:\n  git add <files>",
            code=1,
        )

    except LLMError as e:
        _error_exit(str(e), code=2)

    except InvalidMessageError as e:
        _error_exit(
            f"Generated message is invalid: {e}",
            hint="This is likely a temporary issue. Try again.",
            code=2,
        )

    except subprocess.CalledProcessError as e:
        output = (
            e.stderr or e.stdout or "git commit exited without creating a commit"
        ).strip()
        _error_exit(f"Git commit failed: {output}", code=1)

    except KeyboardInterrupt:
        typer.echo("\n\nInterrupted by user", err=True)
        raise typer.Exit(code=130)


# =============================================================================
# Private Helper Functions
# =============================================================================


def _load_config(
    model: Optional[str] = None,
    copy: bool = False,
    format: Optional[str] = None,
    history_depth: Optional[int] = None,
    temperature: Optional[float] = None,
    max_tokens: Optional[int] = None,
    max_diff_bytes: Optional[int] = None,
    include_branch: bool = False,
) -> ConfigDict:
    """Load and merge configuration from all sources.

    Configuration is loaded from multiple sources with the following
    precedence (highest to lowest):

    1. CLI arguments (passed to this function)
    2. Environment variables (GMUSE_*)
    3. Configuration file (.gmuse.toml or pyproject.toml)
    4. Built-in defaults

    Args:
        model: CLI model override.
        copy: CLI copy to clipboard flag.
        format: CLI format override.
        history_depth: CLI history depth override.
        temperature: CLI temperature override.
        max_tokens: CLI max_tokens override.
        max_diff_bytes: CLI max_diff_bytes override.
        include_branch: CLI include branch flag.

    Returns:
        Merged and validated configuration dictionary.

    Raises:
        ConfigError: If the merged configuration is invalid.
    """
    # Build CLI args dict (only non-None values)
    cli_args: dict[str, Any] = {}
    if model is not None:
        cli_args["model"] = model
    if copy:
        cli_args["copy_to_clipboard"] = copy
    if format is not None:
        cli_args["format"] = format
    if history_depth is not None:
        cli_args["history_depth"] = history_depth
    if temperature is not None:
        cli_args["temperature"] = temperature
    if max_tokens is not None:
        cli_args["max_tokens"] = max_tokens
    if max_diff_bytes is not None:
        cli_args["max_diff_bytes"] = max_diff_bytes
    if include_branch:
        cli_args["include_branch"] = include_branch

    config = resolve_config(cli_args=cli_args, validate=True)
    logger.debug(f"Configuration loaded: {config}")

    return config


def _is_interactive_terminal() -> bool:
    """Return True when stdin and stdout are both attached to a TTY."""
    return sys.stdin.isatty() and sys.stdout.isatty()


def _copy_to_clipboard(message: str) -> None:
    """Copy message to clipboard with user feedback.

    Attempts to copy using pyperclip. Displays success message or
    warning if pyperclip is not installed or clipboard operation fails.

    Args:
        message: The text to copy to clipboard.
    """
    try:
        import pyperclip  # type: ignore

        pyperclip.copy(message)
        typer.secho("✓ Copied to clipboard", fg=typer.colors.GREEN, err=True)
    except ImportError:
        typer.secho(
            "Warning: pyperclip not installed. Install with: pip install 'gmuse[clipboard]'",
            fg=typer.colors.YELLOW,
            err=True,
        )
    except Exception as e:
        typer.secho(
            f"Warning: Could not copy to clipboard: {e}",
            fg=typer.colors.YELLOW,
            err=True,
        )


def _error_exit(message: str, code: int = 1, hint: Optional[str] = None) -> None:
    """Display error message and exit with specified code.

    Args:
        message: The error message to display.
        code: Exit code (default: 1).
        hint: Optional helpful hint to display after the error.

    Raises:
        typer.Exit: Always raises to exit the application.
    """
    typer.secho(f"Error: {message}", fg=typer.colors.RED, err=True)
    if hint:
        typer.echo(f"\n{hint}", err=True)
    raise typer.Exit(code=code)


def _format_dry_run_output(
    model: Optional[str],
    format: str,
    truncated: bool,
    system_prompt: str,
    user_prompt: str,
) -> str:
    """Format the dry-run output for CLI display.

    Produces a plain-text block containing a metadata header and labeled
    SYSTEM PROMPT / USER PROMPT sections so the user can inspect what
    would be sent to the LLM provider.

    Args:
        model: Resolved model name (or None if not configured).
        format: Message format (freeform, conventional, gitmoji).
        truncated: Whether the staged diff was truncated.
        system_prompt: The system prompt that would be sent.
        user_prompt: The user prompt that would be sent.

    Returns:
        Formatted string suitable for printing to stdout.

    Example:
        >>> output = _format_dry_run_output(
        ...     model="gpt-4",
        ...     format="conventional",
        ...     truncated=False,
        ...     system_prompt="You are a commit helper.",
        ...     user_prompt="Diff: ...",
        ... )
        >>> print(output)
        MODEL: gpt-4
        FORMAT: conventional
        TRUNCATED: false
        <BLANKLINE>
        SYSTEM PROMPT:
        You are a commit helper.
        <BLANKLINE>
        USER PROMPT:
        Diff: ...
    """
    model_str = model or "none"
    truncated_str = "true" if truncated else "false"
    return (
        f"MODEL: {model_str}\n"
        f"FORMAT: {format}\n"
        f"TRUNCATED: {truncated_str}\n"
        "\n"
        "SYSTEM PROMPT:\n```\n"
        f"{system_prompt}\n"
        "\n```\n\n"
        "USER PROMPT:\n```\n"
        f"{user_prompt}"
        "\n```"
    )
