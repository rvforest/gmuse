"""Send judge requests through LiteLLM and record them in Inspect."""

import asyncio

from inspect_ai.model import (
    ChatMessage,
    ChatMessageSystem,
    ChatMessageUser,
    GenerateConfig,
    Model,
    ModelAPI,
    ModelOutput,
    StopReason,
    get_model,
    modelapi,
)
from inspect_ai.tool import ToolChoice, ToolInfo
from litellm import ModelResponse, acompletion

from gmuse.credentials import infer_provider_from_model, resolve_provider_credential
from gmuse.exceptions import CredentialLookupTimeout
from gmuse.llm import completion_usage

from .errors import OperationalFailure, classify_error
from .inspect_usage import to_inspect_usage

_STOP_REASONS: dict[str, StopReason] = {
    "stop": "stop",
    "length": "max_tokens",
    "content_filter": "content_filter",
    "tool_calls": "tool_calls",
}


def _api_key(model: str, timeout: float | None) -> str | None:
    provider = infer_provider_from_model(model)
    if provider is None:
        return None
    credential = resolve_provider_credential(provider, completion_timeout=timeout)
    if credential is not None and credential.source == "timeout":
        raise CredentialLookupTimeout(f"Credential lookup for {provider} timed out.")
    return credential.raw_value if credential is not None else None


@modelapi(name="gmuse-litellm")
class LiteLLMJudgeAPI(ModelAPI):
    """Forward one text generation call and return a native Inspect model output."""

    async def generate(
        self,
        input: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> ModelOutput:
        """Convert the blinded text prompt and its response for native logging.

        Args:
            input: System and user messages for one rubric judgment.
            tools: Tool definitions supplied by Inspect. The judge ignores them.
            tool_choice: Tool selection supplied by Inspect. The judge ignores it.
            config: Request settings, including the timeout and response token limit.

        Returns:
            Inspect model output containing the response and available token usage.

        Raises:
            ValueError: If the input contains unsupported message roles or the
                provider does not return a non-streaming response.
        """
        messages: list[dict[str, str]] = []
        for message in input:
            if not isinstance(message, (ChatMessageSystem, ChatMessageUser)):
                raise ValueError("The judge accepts system and user messages only")
            messages.append({"role": message.role, "content": message.text})
        try:
            api_key = self.api_key or await asyncio.to_thread(
                _api_key, self.model_name, config.timeout
            )
            response = await acompletion(
                model=self.model_name,
                messages=messages,
                api_key=api_key,
                max_tokens=config.max_tokens,
                timeout=config.timeout,
                num_retries=0,
            )
        except Exception as error:
            # Inspect records API exceptions in native model events. Only expose
            # classified guidance; provider bodies can contain credentials.
            raise OperationalFailure(classify_error(error)) from None
        if not isinstance(response, ModelResponse):
            raise ValueError("Expected a non-streaming LiteLLM judge response")
        choice = response.choices[0] if response.choices else None
        output = ModelOutput.from_content(
            model=response.model or self.model_name,
            content=(choice.message.content or "") if choice else "",
            stop_reason=_STOP_REASONS.get(
                choice.finish_reason if choice else "", "unknown"
            ),
        )
        if (usage := completion_usage(response)) is not None:
            output.usage = to_inspect_usage(usage)
        return output


def get_judge_model(configured_model: str) -> Model:
    """Wrap the evaluator's LiteLLM model in an Inspect model.

    Args:
        configured_model: LiteLLM model ID selected by the evaluator.

    Returns:
        Inspect model configured to use the selected LiteLLM model.
    """
    return get_model(f"gmuse-litellm/{configured_model}")
