"""Unit tests for gmuse.llm module."""

import os
from types import SimpleNamespace
from unittest import mock

import io
import pytest
from litellm import ModelResponse

from gmuse.exceptions import CredentialLookupTimeout, LLMError
from gmuse import credentials
from gmuse.llm import (
    LLMClient,
    completion_usage,
    detect_provider,
    resolve_model,
)


def test_completion_usage_is_absent_when_provider_omits_usage() -> None:
    assert completion_usage(ModelResponse()) is None


def test_completion_usage_uses_available_counts_for_an_omitted_total() -> None:
    usage = completion_usage(ModelResponse(usage={"prompt_tokens": 12}))
    assert usage is not None
    assert usage.prompt_tokens == usage.total_tokens == 12


def test_completion_usage_reads_attribute_only_usage() -> None:
    response = ModelResponse()
    setattr(
        response,
        "usage",
        SimpleNamespace(
            prompt_tokens=7,
            completion_tokens=2,
            total_tokens=9,
            prompt_tokens_details=None,
            completion_tokens_details=None,
        ),
    )
    usage = completion_usage(response)
    assert usage is not None
    assert usage.prompt_tokens == 7
    assert usage.completion_tokens == 2
    assert usage.total_tokens == 9


class TestDetectProvider:
    """Tests for detect_provider function."""

    def test_detect_openai(self) -> None:
        """Test detecting OpenAI provider."""
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}):
            assert detect_provider() == "openai"

    def test_detect_anthropic(self) -> None:
        """Test detecting Anthropic provider."""
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}):
            assert detect_provider() == "anthropic"

    def test_detect_cohere(self) -> None:
        """Test detecting Cohere provider."""
        with mock.patch.dict(os.environ, {"COHERE_API_KEY": "test"}):
            assert detect_provider() == "cohere"

    def test_detect_azure(self) -> None:
        """Test detecting Azure provider."""
        with mock.patch.dict(os.environ, {"AZURE_API_KEY": "test"}):
            assert detect_provider() == "azure"

    def test_detect_gemini_from_model_env(self) -> None:
        """Detect gemini provider when GMUSE_MODEL indicates a gemini model."""
        with mock.patch.dict(
            os.environ, {"GMUSE_MODEL": "gemini/gemini-3.5-flash-lite"}, clear=True
        ):
            assert detect_provider() == "gemini"

    def test_detect_ollama_from_model_env(self) -> None:
        """Detect ollama provider when GMUSE_MODEL indicates an ollama model."""
        with mock.patch.dict(
            os.environ, {"GMUSE_MODEL": "ollama/llama3.1"}, clear=True
        ):
            assert detect_provider() == "ollama"

    def test_detect_ollama_chat_from_model_env(self) -> None:
        """Detect ollama provider when GMUSE_MODEL uses the ollama_chat prefix."""
        with mock.patch.dict(
            os.environ, {"GMUSE_MODEL": "ollama_chat/llama3.1"}, clear=True
        ):
            assert detect_provider() == "ollama"

    def test_detect_no_provider_raises_error(self) -> None:
        """Test error when no provider API key is set."""
        api_key_name = "_".join(("OPENAI", "API", "KEY"))
        with mock.patch.dict(os.environ, {}, clear=True):
            with pytest.raises(LLMError) as excinfo:
                detect_provider()

            message = str(excinfo.value)
            assert "No LLM provider API key configured" in message
            assert f"gmuse auth set {api_key_name}" in message
            assert f"export {api_key_name}='sk-...'" in message

    def test_detect_openrouter(self) -> None:
        """Test detecting OpenRouter provider from its API key."""
        with mock.patch.dict(os.environ, {"OPENROUTER_API_KEY": "sk-or-test"}):
            assert detect_provider() == "openrouter"

    def test_detect_openrouter_from_model_env(self) -> None:
        """OpenRouter model IDs must not be treated as the nested openai provider."""
        with mock.patch.dict(
            os.environ,
            {"GMUSE_MODEL": "openrouter/openai/gpt-6-luna"},
            clear=True,
        ):
            assert detect_provider() == "openrouter"

    def test_detect_openrouter_from_keyring(self) -> None:
        """The keyring should find OpenRouter when it is the only stored provider."""

        def fake_get_password(service_name: str, username: str) -> str | None:
            if username == "OPENROUTER_API_KEY":
                return "sk-or-dummy"
            return None

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch(
                "gmuse.credentials.keyring.get_password", fake_get_password
            ):
                assert detect_provider() == "openrouter"

    def test_detect_openai_priority(self) -> None:
        """Test OpenAI takes priority when multiple keys present."""
        with mock.patch.dict(
            os.environ,
            {"OPENAI_API_KEY": "sk-test", "ANTHROPIC_API_KEY": "sk-ant-test"},
        ):
            assert detect_provider() == "openai"

    def test_detect_blank_env_falls_back_to_keyring(self) -> None:
        """Blank env values should be treated as missing and fall back to keyring."""

        def fake_get_password(service_name: str, username: str) -> str | None:
            if username == "OPENAI_API_KEY":
                return "stored-secret"
            return None

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "   "}, clear=True):
            with mock.patch(
                "gmuse.credentials.keyring.get_password", fake_get_password
            ):
                assert detect_provider() == "openai"

    def test_detect_provider_from_keyring(self) -> None:
        """The keyring should be consulted when no env vars are set."""

        def fake_get_password(service_name: str, username: str) -> str | None:
            if username == "OPENAI_API_KEY":
                return "stored-secret"
            return None

        with mock.patch.dict(os.environ, {}, clear=True):
            with mock.patch(
                "gmuse.credentials.keyring.get_password", fake_get_password
            ):
                assert detect_provider() == "openai"


class TestResolveModel:
    """Tests for resolve_model function."""

    def test_azure_requires_deployment(self) -> None:
        """Azure credentials alone cannot identify a deployment."""
        with mock.patch.dict(os.environ, {"AZURE_API_KEY": "test"}, clear=True):
            with pytest.raises(LLMError, match="azure/<deployment-name>"):
                LLMClient()

    def test_azure_deployment_selection(self) -> None:
        """Explicit model selection wins over the environment."""
        with mock.patch.dict(
            os.environ, {"GMUSE_MODEL": "azure/env-deployment"}, clear=True
        ):
            assert resolve_model("azure") == "azure/env-deployment"
            assert (
                resolve_model("azure", "azure/cli-deployment") == "azure/cli-deployment"
            )

    def test_resolve_explicit_model(self) -> None:
        """Test resolving with explicit model parameter."""
        assert resolve_model("openai", "gpt-4") == "gpt-4"
        assert resolve_model("anthropic", "claude-3-opus") == "claude-3-opus"

    def test_resolve_from_env_var(self) -> None:
        """Test resolving model from GMUSE_MODEL env var."""
        with mock.patch.dict(os.environ, {"GMUSE_MODEL": "gpt-3.5-turbo"}):
            assert resolve_model("openai") == "gpt-3.5-turbo"

    def test_resolve_auto_detect_openai(self) -> None:
        """Test auto-detecting OpenAI model."""
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            model = resolve_model("openai")
            assert model == "openai/gpt-6-luna"

    def test_resolve_auto_detect_anthropic(self) -> None:
        """Test auto-detecting Anthropic model."""
        with mock.patch.dict(
            os.environ, {"ANTHROPIC_API_KEY": "sk-ant-test"}, clear=True
        ):
            model = resolve_model("anthropic")
            assert model == "anthropic/claude-haiku-5-5"

    def test_resolve_explicit_overrides_env(self) -> None:
        """Test explicit model parameter overrides environment."""
        with mock.patch.dict(os.environ, {"GMUSE_MODEL": "gpt-3.5-turbo"}):
            assert resolve_model("anthropic", "claude-3-opus") == "claude-3-opus"

    def test_resolve_requires_explicit_cohere_model(self) -> None:
        """A Cohere key alone should produce actionable model setup instructions."""
        with mock.patch.dict(os.environ, {"COHERE_API_KEY": "test"}, clear=True):
            provider = detect_provider()
            assert provider == "cohere"
            with pytest.raises(
                LLMError, match="No default model configured for provider 'cohere'"
            ) as error:
                resolve_model(provider)

        message = str(error.value)
        assert "GMUSE_MODEL" in message
        assert "--model" in message
        assert "config.toml" in message

    def test_resolve_from_provider(self) -> None:
        """Test resolving model from explicit provider."""
        with mock.patch.dict(os.environ, {}, clear=True):
            assert resolve_model("gemini") == "gemini/gemini-3.5-flash-lite"

    def test_resolve_unmapped_provider_raises_error(self) -> None:
        """Test that providers without default models raise an error."""
        with mock.patch.dict(os.environ, {}, clear=True):
            # bedrock is a valid provider but not in _DEFAULT_MODELS
            with pytest.raises(
                LLMError, match="No default model configured for provider 'bedrock'"
            ):
                resolve_model("bedrock")

            # huggingface is a valid provider but not in _DEFAULT_MODELS
            with pytest.raises(
                LLMError,
                match="No default model configured for provider 'huggingface'",
            ):
                resolve_model("huggingface")

    def test_resolve_unmapped_provider_with_explicit_model(self) -> None:
        """Test that unmapped providers work with explicit model."""
        with mock.patch.dict(os.environ, {}, clear=True):
            # Should work when model is explicitly provided
            assert (
                resolve_model("cohere", "command-r7b-12-2024") == "command-r7b-12-2024"
            )
            assert (
                resolve_model("bedrock", "anthropic.claude-v2") == "anthropic.claude-v2"
            )
            assert (
                resolve_model("huggingface", "meta-llama/Llama-2-7b-hf")
                == "meta-llama/Llama-2-7b-hf"
            )

    def test_resolve_unmapped_provider_with_env_model(self) -> None:
        """Test that unmapped providers work with GMUSE_MODEL env var."""
        with mock.patch.dict(
            os.environ, {"GMUSE_MODEL": "my-custom-model"}, clear=True
        ):
            # Should work when GMUSE_MODEL is set
            assert resolve_model("cohere") == "my-custom-model"
            assert resolve_model("bedrock") == "my-custom-model"
            assert resolve_model("huggingface") == "my-custom-model"


class TestLLMClient:
    """Tests for LLMClient class."""

    @pytest.mark.parametrize("via_env", [False, True])
    def test_azure_custom_deployment_reaches_completion(self, via_env: bool) -> None:
        """Detect Azure and pass its custom deployment to LiteLLM."""
        model = "azure/my-custom-deployment"
        env = {"AZURE_API_KEY": "test"}
        if via_env:
            env["GMUSE_MODEL"] = model
        response = mock.Mock()
        response.choices = [mock.Mock(message=mock.Mock(content="Generated message"))]
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch(
                "gmuse.llm.litellm.completion", return_value=response
            ) as completion,
        ):
            client = LLMClient(model=None if via_env else model)
            assert client.provider == "azure"
            assert client.generate(system_prompt="System", user_prompt="Diff") == (
                "Generated message"
            )
        assert completion.call_args.kwargs["model"] == model

    def test_init_with_explicit_model(self) -> None:
        """Test initializing client with explicit model."""
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4", timeout=60)
        assert client.model == "gpt-4"
        assert client.timeout == 60
        assert client.provider == "openai"

    def test_init_auto_detects_provider(self) -> None:
        """Test initializing client auto-detects provider from environment."""
        with mock.patch.dict(os.environ, {"GEMINI_API_KEY": "test"}, clear=True):
            client = LLMClient(model=None)
            # model should be auto-resolved to gemini default
            assert client.model == "gemini/gemini-3.5-flash-lite"
            assert client.provider == "gemini"

    def test_init_auto_detects_model(self) -> None:
        """Test initializing client auto-detects model from environment."""
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient()
            assert client.model == "openai/gpt-6-luna"
            assert client.timeout == 30
            assert client.provider == "openai"

    def test_init_raises_on_credential_lookup_timeout(self) -> None:
        """Test initializing the client when credential lookup times out."""
        timeout_resolution = credentials.CredentialResolution(
            variable_name="OPENAI_API_KEY",
            source="timeout",
            raw_value=None,
            masked_value=None,
            is_managed=False,
        )

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            with mock.patch(
                "gmuse.llm.resolve_provider_credential",
                return_value=timeout_resolution,
            ):
                with pytest.raises(CredentialLookupTimeout, match="timed out"):
                    LLMClient(model="gpt-4", credential_lookup_timeout=0.2)

    @pytest.mark.parametrize(
        "model",
        [
            "openai/gpt-6-luna",
            "gpt-6-luna",
            "openrouter/openai/gpt-6-luna",
            "anthropic/claude-haiku-5-5",
            "claude-haiku-5-5",
            "openrouter/anthropic/claude-haiku-5-5",
            "gemini/gemini-3.5-flash-lite",
            "openrouter/google/gemini-3.5-flash-lite",
            "gemini-3.5-flash-lite",
        ],
    )
    @mock.patch("gmuse.llm.litellm")
    def test_omit_temperature(self, mock_litellm: mock.Mock, model: str) -> None:
        """Omit unsupported sampling settings for default models and aliases."""
        mock_litellm.completion.return_value.choices = [
            mock.Mock(message=mock.Mock(content="ok"))
        ]
        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            LLMClient(model=model).generate(
                system_prompt="system", user_prompt="diff", temperature=0.3
            )
        assert "temperature" not in mock_litellm.completion.call_args.kwargs

    @mock.patch("gmuse.llm.litellm")
    def test_generate_success(self, mock_litellm: mock.Mock) -> None:
        """Test successful message generation."""
        mock_response = mock.Mock()
        mock_response.choices = [
            mock.Mock(message=mock.Mock(content="Generated commit message"))
        ]
        mock_litellm.completion.return_value = mock_response

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            result = client.generate(
                system_prompt="You are a commit message generator.",
                user_prompt="Generate a message",
            )

            assert result == "Generated commit message"
            mock_litellm.completion.assert_called_once()
            assert mock_litellm.completion.call_args.kwargs["temperature"] == 0.7
            assert mock_litellm.completion.call_args.kwargs["max_tokens"] == 2000

    @pytest.mark.parametrize(
        ("choice", "error"),
        [
            ({"finish_reason": "stop", "message": "Generated message"}, None),
            ({"message": "Generated message"}, None),
            ({"finish_reason": "length", "message": "Cut off"}, "was truncated"),
            ({"finish_reason": "max_tokens", "message": ""}, "was truncated"),
            ({"finish_reason": "MAX_TOKENS", "message": None}, "was truncated"),
            ({"finish_reason": "stop", "message": ""}, "empty response"),
            ({"finish_reason": "stop", "message": "   "}, "empty response"),
            (None, "empty response"),
        ],
    )
    @mock.patch("gmuse.llm.litellm")
    def test_generate_finish_reason(
        self, mock_litellm: mock.Mock, choice: dict | None, error: str | None
    ) -> None:
        """Reject truncated text and allow complete text without finish metadata."""
        from types import SimpleNamespace

        mock_litellm.completion.return_value.choices = []
        if choice is not None:
            fields = {**choice, "message": SimpleNamespace(content=choice["message"])}
            mock_litellm.completion.return_value.choices = [SimpleNamespace(**fields)]

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            if error:
                with pytest.raises(LLMError, match=error):
                    client.generate(system_prompt="System", user_prompt="Diff")
            else:
                assert (
                    client.generate(system_prompt="System", user_prompt="Diff")
                    == "Generated message"
                )

    @mock.patch("gmuse.llm.litellm")
    def test_generate_auth_error(self, mock_litellm: mock.Mock) -> None:
        """Test handling authentication errors."""
        mock_litellm.get_llm_provider.return_value = (None, "openai", None, None)
        mock_litellm.completion.side_effect = Exception("API key invalid")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            with pytest.raises(LLMError, match="Authentication failed") as excinfo:
                client.generate(
                    system_prompt="System",
                    user_prompt="User",
                )

            message = str(excinfo.value)
            assert "Check your provider credentials" in message
            assert "gmuse auth status" in message
            assert "OPENAI_API_KEY" not in message
            assert "ANTHROPIC_API_KEY" not in message

    @mock.patch("gmuse.llm.litellm")
    def test_generate_timeout_error(self, mock_litellm: mock.Mock) -> None:
        """Test handling timeout errors."""
        mock_litellm.completion.side_effect = Exception("Request timed out")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4", timeout=30)
            with pytest.raises(LLMError, match="Request timed out after 30 seconds"):
                client.generate(
                    system_prompt="System",
                    user_prompt="User",
                )

    @mock.patch("gmuse.llm.litellm")
    def test_generate_rate_limit_error(self, mock_litellm: mock.Mock) -> None:
        """Test handling rate limit errors."""
        mock_litellm.completion.side_effect = Exception("Rate limit exceeded")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            with pytest.raises(LLMError, match="Rate limit exceeded"):
                client.generate(
                    system_prompt="System",
                    user_prompt="User",
                )

    @mock.patch("gmuse.llm.litellm")
    def test_generate_network_error(self, mock_litellm: mock.Mock) -> None:
        """Test handling network errors."""
        mock_litellm.completion.side_effect = Exception("Network error occurred")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            with pytest.raises(LLMError, match="Network error"):
                client.generate(
                    system_prompt="System",
                    user_prompt="User",
                )

    @mock.patch("gmuse.llm.litellm")
    def test_generate_generic_error(self, mock_litellm: mock.Mock) -> None:
        """Test handling generic errors."""
        mock_litellm.completion.side_effect = Exception("Unknown error")

        with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
            client = LLMClient(model="gpt-4")
            with pytest.raises(LLMError, match="Failed to generate commit message"):
                client.generate(
                    system_prompt="System",
                    user_prompt="User",
                )

        @mock.patch("gmuse.llm.litellm")
        def test_generate_suppresses_provider_list_prints(
            self, mock_litellm: mock.Mock, capsys
        ) -> None:
            """Ensure we suppress litellm 'Provider List' prints during generation unless GMUSE_DEBUG=true."""

            # Create a side effect that prints the provider list and then returns a success response
            def fake_completion(*args, **kwargs):
                print("Provider List: https://docs.litellm.ai/docs/providers")

                class R:
                    class Choice:
                        class Message:
                            content = "Generated commit message"

                        message = Message()

                    choices = [Choice()]

                return R()

            mock_litellm.completion.side_effect = fake_completion

            with mock.patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test"}, clear=True):
                client = LLMClient(model="gpt-4")
                # Ensure GMUSE_DEBUG not set -> the provider list should be suppressed
                os.environ.pop("GMUSE_DEBUG", None)
                result = client.generate(
                    system_prompt="You are a commit message generator.",
                    user_prompt="Generate a message",
                )
                assert result == "Generated commit message"
                captured = capsys.readouterr()
                assert "Provider List" not in captured.out

                # Now set GMUSE_DEBUG: provider list should appear
                os.environ["GMUSE_DEBUG"] = "1"
                result = client.generate(
                    system_prompt="You are a commit message generator.",
                    user_prompt="Generate a message",
                )
                captured = capsys.readouterr()
                assert "Provider List" in captured.out

    def test_suppress_litellm_output_respects_gmuse_debug(self) -> None:
        """When GMUSE_DEBUG is set, the context manager should not suppress output."""
        from gmuse.llm import _suppress_litellm_output

        # Ensure GMUSE_DEBUG set
        import os

        os.environ["GMUSE_DEBUG"] = "1"
        try:
            import sys

            # Capture stdout while inside the context manager
            old_stdout = sys.stdout
            try:
                sys.stdout = io.StringIO()
                with _suppress_litellm_output():
                    print("visible")
                out = sys.stdout.getvalue()
                assert "visible" in out
            finally:
                sys.stdout = old_stdout
        finally:
            os.environ.pop("GMUSE_DEBUG", None)
