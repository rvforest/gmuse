"""Resolve judge models through Inspect and support the locked OpenAI SDK."""

from inspect_ai.model import (
    ChatMessage,
    ChatMessageSystem,
    ChatMessageUser,
    GenerateConfig,
    Model,
    ModelAPI,
    ModelOutput,
    ModelUsage,
    get_model,
    modelapi,
)
from inspect_ai.tool import ToolChoice, ToolInfo
from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionMessageParam


@modelapi(name="gmuse-openai-judge")
class OpenAIJudgeAPI(ModelAPI):
    """Send one OpenAI chat request and let Inspect log it as a model event.

    Inspect's bundled OpenAI adapter requires SDK 3.x. The current gmuse lock
    uses SDK 2.x for LiteLLM.
    """

    async def generate(
        self,
        input: list[ChatMessage],
        tools: list[ToolInfo],
        tool_choice: ToolChoice,
        config: GenerateConfig,
    ) -> ModelOutput:
        """Convert the blinded text prompt and its response for native logging."""
        messages: list[ChatCompletionMessageParam] = []
        for message in input:
            if isinstance(message, ChatMessageSystem):
                messages.append({"role": "system", "content": message.text})
            elif isinstance(message, ChatMessageUser):
                messages.append({"role": "user", "content": message.text})
            else:
                raise ValueError("The judge accepts system and user messages only")
        async with AsyncOpenAI(
            api_key=self.api_key, base_url=self.base_url, max_retries=0
        ) as client:
            response = await client.chat.completions.create(
                model=self.model_name,
                messages=messages,
                max_completion_tokens=config.max_tokens,
                timeout=config.timeout,
            )
        choice = response.choices[0] if response.choices else None
        output = ModelOutput.from_content(
            model=response.model,
            content=(choice.message.content or "") if choice else "",
        )
        if response.usage:
            output.usage = ModelUsage(
                input_tokens=response.usage.prompt_tokens,
                output_tokens=response.usage.completion_tokens,
                total_tokens=response.usage.total_tokens,
            )
        return output


def get_judge_model(configured_model: str) -> Model:
    """Resolve an Inspect model, adapting OpenAI to the SDK in gmuse's lock."""
    if configured_model.startswith("openai/"):
        configured_model = configured_model.replace("openai/", "gmuse-openai-judge/", 1)
    return get_model(configured_model)
