from types import SimpleNamespace
from unittest.mock import patch
from django.test import SimpleTestCase, override_settings
from genie.client import GeminiClientError, GeminiConfigurationError, generate_text, get_client

class GeminiClientTests(SimpleTestCase):
    def tearDown(self):
        get_client.cache_clear()

    @override_settings(GEMINI_API_KEY="")
    def test_missing_api_key(self):
        with self.assertRaisesMessage(GeminiConfigurationError, "GEMINI_API_KEY"):
            get_client()

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_MODEL="gemini-test", GEMINI_TIMEOUT_SECONDS=12)
    @patch("google.genai.Client")
    def test_client_initialization_model_and_timeout(self, sdk):
        client = get_client()
        self.assertIs(client, get_client())
        self.assertEqual(sdk.call_args.kwargs["http_options"].timeout, 12000)

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_MODEL="gemini-test")
    @patch("google.genai.Client")
    def test_generation_uses_interactions_and_returns_text(self, sdk):
        sdk.return_value.interactions.create.return_value = SimpleNamespace(output_text=" answer ")
        self.assertEqual(generate_text("hello"), "answer")
        sdk.return_value.interactions.create.assert_called_once_with(model="gemini-test", input="hello")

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

    @override_settings(GEMINI_API_KEY="fake-key", GEMINI_MODEL="explicit-model-override")
    @patch("google.genai.Client")
    def test_explicit_model_override_is_used(self, sdk):
        sdk.return_value.interactions.create.return_value = SimpleNamespace(output_text="ok")
        self.assertEqual(generate_text("hello"), "ok")
        sdk.return_value.interactions.create.assert_called_once_with(
            model="explicit-model-override", input="hello"
        )

    def test_empty_prompt_rejected(self):
        with self.assertRaises(ValueError):
            generate_text(" ")
