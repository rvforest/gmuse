"""Translate and aggregate provider-reported usage in Inspect logs."""

from inspect_ai.model import ModelUsage

from gmuse.llm import CompletionUsage


def to_inspect_usage(usage: CompletionUsage) -> ModelUsage:
    """Translate LiteLLM counts, accounting for cached prompt tokens.

    Args:
        usage: Normalized token counts from a provider response.
    """
    return ModelUsage(
        input_tokens=usage.prompt_tokens
        - (usage.cache_read_tokens or 0)
        - (usage.cache_write_tokens or 0),
        input_tokens_cache_read=usage.cache_read_tokens,
        input_tokens_cache_write=usage.cache_write_tokens,
        output_tokens=usage.completion_tokens,
        reasoning_tokens=usage.reasoning_tokens,
        total_tokens=usage.total_tokens,
    )


def add_usage(totals: dict[str, ModelUsage], key: str, usage: ModelUsage) -> None:
    """Accumulate a response's usage without dropping existing model totals.

    Args:
        totals: Usage totals to update in place.
        key: Model or role identifier.
        usage: Reported usage for one response.
    """
    totals[key] = totals[key] + usage if key in totals else usage
