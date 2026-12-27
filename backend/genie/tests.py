from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, override_settings
from google.genai.errors import ClientError, ServerError
from genie.client import (
    GeminiClientError,
    GeminiConfigurationError,
    OpenAIConfigurationError,
    generate_text,
    get_client,
    get_openai_client,
)

class GeminiClientTests(SimpleTestCase):
    def tearDown(self):
        get_client.cache_clear()
        get_openai_client.cache_clear()

    @override_settings(OPENAI_API_KEY="", OPENAI_MODEL="gpt-test")
    def test_missing_openai_api_key(self):
        with self.assertRaisesMessage(OpenAIConfigurationError, "OpenAI API key"):
            get_openai_client()

    @override_settings(
        OPENAI_API_KEY="fake-openai-key",
        OPENAI_MODEL="gpt-test",
        OPENAI_TIMEOUT_SECONDS=8,
    )
    @patch("openai.OpenAI")
    def test_openai_client_is_bounded_and_disables_sdk_retries(self, sdk):
        client = get_openai_client()
        self.assertIs(client, get_openai_client())
        sdk.assert_called_once_with(
            api_key="fake-openai-key", timeout=8, max_retries=0
        )

    @override_settings(GEMINI_API_KEY="")
    def test_missing_api_key(self):
        with self.assertRaisesMessage(GeminiConfigurationError, "GEMINI_API_KEY"):
            get_client()

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_MODEL="gemini-test", GEMINI_TIMEOUT_SECONDS=12)
    @patch("google.genai.Client")
    def test_client_initialization_model_and_timeout(self, sdk):
        client = get_client()
        self.assertIs(client, get_client())
        http_options = sdk.call_args.kwargs["http_options"]
        self.assertEqual(http_options.timeout, 12000)
        self.assertEqual(http_options.retry_options.attempts, 1)

    @override_settings(
        GEMINI_API_KEY="fake-key",
        GEMINI_MODEL="gemini-test",
        GEMINI_TIMEOUT_SECONDS=7,
    )
    @patch("google.genai.Client")
    def test_generation_uses_interactions_and_returns_text(self, sdk):
        sdk.return_value.interactions.create.return_value = SimpleNamespace(output_text=" answer ")
        self.assertEqual(generate_text("hello"), "answer")
        sdk.return_value.interactions.create.assert_called_once_with(
            model="gemini-test", input="hello", timeout=7
        )

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_TIMEOUT_SECONDS=7)
    @patch("google.genai.Client")
    def test_provider_429_is_sanitized_without_retry(self, sdk):
        sdk.return_value.interactions.create.side_effect = ClientError(
            429,
            {"error": {"status": "RESOURCE_EXHAUSTED", "message": "private quota detail"}},
        )
        with self.assertRaisesMessage(GeminiClientError, "Gemini request failed") as caught:
            generate_text("hello")
        self.assertNotIn("private quota detail", str(caught.exception))
        sdk.return_value.interactions.create.assert_called_once()

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_TIMEOUT_SECONDS=7)
    @patch("google.genai.Client")
    def test_provider_503_is_sanitized_without_retry(self, sdk):
        sdk.return_value.interactions.create.side_effect = ServerError(
            503,
            {"error": {"status": "UNAVAILABLE", "message": "private upstream detail"}},
        )
        with self.assertRaisesMessage(GeminiClientError, "Gemini request failed") as caught:
            generate_text("hello")
        self.assertNotIn("private upstream detail", str(caught.exception))
        sdk.return_value.interactions.create.assert_called_once()

    @override_settings(GEMINI_API_KEY="fake-key")
    @patch("google.genai.Client")
    def test_empty_response(self, sdk):
        sdk.return_value.interactions.create.return_value = SimpleNamespace(output_text=" ")
        with self.assertRaisesMessage(GeminiClientError, "empty response"):
            generate_text("hello")

    @override_settings(GEMINI_API_KEY="fake-key")
    @patch("google.genai.Client")
    def test_network_error_safe_and_redacted(self, sdk):
        sdk.return_value.interactions.create.side_effect = RuntimeError("fake-key leaked")
        with self.assertRaises(GeminiClientError) as caught:
            generate_text("hello")
        self.assertNotIn("fake-key", str(caught.exception))

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_MODEL="gemini-helium")
    def test_default_model_configuration(self):
        from django.conf import settings
        self.assertEqual(settings.GEMINI_MODEL, "gemini-helium")

    @override_settings(
        GEMINI_API_KEY="fake-key",
        GEMINI_MODEL="explicit-model-override",
        GEMINI_TIMEOUT_SECONDS=30,
    )
    @patch("google.genai.Client")
    def test_explicit_model_override_is_used(self, sdk):
        sdk.return_value.interactions.create.return_value = SimpleNamespace(output_text="ok")
        self.assertEqual(generate_text("hello"), "ok")
        sdk.return_value.interactions.create.assert_called_once_with(
            model="explicit-model-override", input="hello", timeout=30.0
        )

    def test_empty_prompt_rejected(self):
        with self.assertRaises(ValueError):
            generate_text(" ")
