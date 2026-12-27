# Default Models

This page documents gmuse's default LLM model choices and the rationale.

## Default mapping (economy-focused)

- **openai**: `openai/gpt-6-luna`
- **anthropic**: `anthropic/claude-haiku-5-5`
- **gemini**: `gemini/gemini-3.5-flash-lite`

## Rationale

The defaults prefer smaller/light/mini/haiku variants intended to be lower-cost and
lower-latency while still providing reliable instruction-following for short
text generation tasks such as commit message generation. Users can override
these defaults using the `GMUSE_MODEL` environment variable or the `--model`
CLI option for a single invocation.

## Notes

- Azure has no default: configure `azure/<deployment-name>` explicitly. The former
  `gpt-4o-mini` default has been removed; configure `azure/gpt-4o-mini` if that
  is your deployment name.

- Cohere's previous default, `command-light`, was deprecated. If you relied on
  that default, select a supported Cohere model with `--model`, `GMUSE_MODEL`,
  or the `model` setting in your config file.

- These defaults may be updated over time as providers introduce newer, more
  cost-efficient variants. If you need higher quality or advanced capabilities
  (e.g., long-form reasoning or large-context agents), specify a stronger
  model via `--model` or config file.
