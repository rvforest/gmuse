"""Shared, credential-safe presentation for the maintainer eval CLI."""

from __future__ import annotations

import os
from collections import defaultdict
from collections.abc import Iterable

import typer
from rich import box
from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .errors import failure_guidance


def _console(*, err: bool = False) -> Console:
    color_disabled = "NO_COLOR" in os.environ or os.environ.get("CLICOLOR") == "0"
    return Console(
        stderr=err,
        force_terminal=False if os.environ.get("TERM") == "dumb" else None,
        no_color=True if color_disabled else None,
        highlight=False,
        markup=False,
    )


def line(message: str = "", *, err: bool = False) -> None:
    """Print literal explanatory text, wrapping to the available width.

    Args:
        message: Literal explanatory text.
        err: Whether to write to standard error.
    """
    text = Text(message)
    for label, style in (("Warning:", "yellow"), ("Error:", "red")):
        if message.startswith(label):
            text.stylize(style, 0, len(label))
    _console(err=err).print(text)


def status(value: str) -> None:
    """Print a labeled outcome whose meaning does not depend on color.

    Args:
        value: Human-readable outcome label.
    """
    style = (
        "red"
        if "failed" in value
        else "yellow"
        if value in {"unscored", "partially completed"}
        else "green"
    )
    console = _console()
    console.print()
    console.print(Text.assemble("Status: ", (value, f"bold {style}")))


def counts(rows: Iterable[tuple[str, int]], *, caption: str | None = None) -> None:
    """Render compact counts in a table that also reads well without borders.

    Args:
        rows: Labels and their corresponding counts.
        caption: Optional explanation below the table.
    """
    table = Table(
        box=box.SIMPLE_HEAD,
        show_edge=False,
        pad_edge=False,
        padding=(0, 2),
        header_style="bold",
    )
    table.add_column("Result")
    table.add_column("Count", justify="right", no_wrap=True)
    for label, value in rows:
        style = ""
        if any(word in label.lower() for word in ("failed", "failures", "errors")):
            style = "red" if value else ""
        elif label in {"Skipped", "Unscored", "Warnings"}:
            style = "yellow" if value else ""
        table.add_row(Text(f"{label}:", style=style), Text(str(value), style=style))
    console = _console()
    console.print(table)
    if caption:
        console.print(Text(caption, style="dim"))


def failure(message: str, *, phase: str = "failed", err: bool = False) -> None:
    """Reserve a panel for an execution or preflight failure.

    Args:
        message: Safe failure description and remediation.
        phase: Outcome label describing when execution failed.
        err: Whether to write to standard error.
    """
    console = _console(err=err)
    console.print(Text.assemble("Status: ", (phase, "bold red")))
    console.print(Panel(Text(f"Error: {message}"), title="Error", border_style="red"))


def diagnostics(
    items: Iterable[tuple[str, str]], *, unit: str, warning: bool = False
) -> None:
    """Group safe categories by cause and identify affected models or samples.

    Args:
        items: Safe error categories paired with affected identifiers.
        unit: Count label, such as entries or samples.
        warning: Whether these diagnostics describe warnings.
    """
    grouped: dict[str, list[str]] = defaultdict(list)
    for category, identifier in items:
        grouped[category].append(identifier)
    for category, affected in grouped.items():
        message = Text.assemble(
            ("Warning: " if warning else "Error: ", "yellow" if warning else "red"),
            f"{category} ({len(affected)} {unit}). ",
            failure_guidance(category),
            "\nAffected: ",
            (", ".join(dict.fromkeys(affected)), "bold"),
        )
        _console().print(message)


def literal(message: str) -> None:
    """Keep artifact paths and shell commands intact, even on narrow terminals.

    Args:
        message: Labeled path or copyable command.
    """
    typer.echo(message)


def issue(message: str, identifiers: Iterable[str], *, warning: bool) -> None:
    """Render a grouped asset diagnostic with explicit severity and identifiers.

    Args:
        message: Shared validation message.
        identifiers: Affected asset identifiers or paths.
        warning: Whether this is an advisory finding.
    """
    text = Text.assemble(
        ("Warning: " if warning else "Error: ", "yellow" if warning else "red"),
        message,
        "\nAffected: ",
        (", ".join(dict.fromkeys(identifiers)), "bold"),
    )
    console = _console()
    console.print(
        text if warning else Panel(text, title="Validation failed", border_style="red")
    )


def heading(title: str) -> None:
    """Start a visually separated output block.

    Args:
        title: Short block title.
    """
    console = _console()
    console.print()
    console.print(Text(title, style="bold"))


def context(command: str, fields: Iterable[tuple[str, str]]) -> None:
    """Render an aligned command summary without a surrounding panel.

    Args:
        command: Maintainer eval command name.
        fields: Summary labels and literal values.
    """
    console = _console()
    console.print()
    console.print(Text(f"gmuse eval / {command}", style="bold"))
    console.print()
    table = Table.grid(padding=(0, 2))
    table.add_column(style="dim")
    table.add_column()
    for label, value in fields:
        table.add_row(Text(f"{label}:"), Text(value))
    console.print(table)


def artifact(label: str, value: str) -> None:
    """Print a bold artifact label above an intact path or viewer command.

    Args:
        label: Description of the artifact or command.
        value: Literal path or shell command, printed without wrapping.
    """
    _console().print(Text(f"{label}:", style="bold"))
    literal(value)
    literal("")
