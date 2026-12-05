"""Local checks performed before Inspect execution or provider requests."""

from pathlib import Path
from tempfile import TemporaryFile

from gmuse.credentials import (
    build_missing_credential_error,
    infer_provider_from_model,
    resolve_provider_credential,
)


class PreflightError(ValueError):
    """An execution cannot start with the supplied local configuration."""


def check_model(model: str, timeout: float = 30) -> None:
    """Check model syntax and credentials using production env/keyring resolution.

    Args:
        model: Explicit LiteLLM model identifier.
        timeout: Maximum credential lookup duration in seconds.
    """
    provider = infer_provider_from_model(model)
    if not model.strip() or provider is None:
        raise PreflightError("Choose a recognized LiteLLM model identifier.")
    credential = resolve_provider_credential(provider, completion_timeout=timeout)
    if credential is None:
        return  # Local or externally authenticated provider.
    if credential.source == "timeout":
        raise PreflightError("Credential lookup timed out. Check the system keyring.")
    if credential.source == "missing":
        raise PreflightError(build_missing_credential_error(credential.variable_name))


def check_directory(directory: Path) -> None:
    """Probe the output filesystem before execution without creating an eval log.

    Args:
        directory: Destination directory to create and probe.
    """
    try:
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryFile(dir=directory) as stream:
            stream.write(b"gmuse preflight")
            stream.flush()
    except OSError as error:
        raise PreflightError(
            "Cannot write output directory. Choose a writable --log-dir or --output parent."
        ) from error
