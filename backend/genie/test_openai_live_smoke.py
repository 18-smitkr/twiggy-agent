"""Opt-in live OpenAI adapter smoke test using synthetic prompt data only.

This test is intentionally skipped unless the operator explicitly opts in.
It makes one paid provider request and does not contact MCP or the catalogue.
"""

import os
import unittest

from django.conf import settings
from django.test import SimpleTestCase

from genie.client import OpenAIConfigurationError, get_openai_client
from genie.model_adapters import OpenAIResponsesAdapter


APPROVAL_VALUE = "I_APPROVE_PAID_OPENAI_CALLS"
LIVE_SMOKE_ENABLED = (
    os.environ.get("OPENAI_SMOKE_APPROVED") == APPROVAL_VALUE
    and bool(settings.OPENAI_API_KEY)
    and bool(settings.OPENAI_MODEL)
)


@unittest.skipUnless(
    LIVE_SMOKE_ENABLED,
    "Set OPENAI_SMOKE_APPROVED=I_APPROVE_PAID_OPENAI_CALLS with OpenAI config to opt in.",
)
class OpenAILiveSyntheticSmokeTest(SimpleTestCase):
    """One genuine Responses API call; synthetic content, no commerce tools."""

    def test_responses_api_returns_text_for_synthetic_restaurant_options(self):
        try:
            client = get_openai_client()
        except OpenAIConfigurationError as exc:
            self.fail(str(exc))

        adapter = OpenAIResponsesAdapter(
            client,
            model=settings.OPENAI_MODEL,
            timeout_seconds=settings.OPENAI_TIMEOUT_SECONDS,
        )
        turn = adapter.start(
            model_input=(
                "Synthetic test only: choose one option for a fictional diner in "
                "Pune with a budget of 500 rupees. Options: Lime Terrace (vegan "
                "bowls, 320 rupees) and Copper Spoon (vegetarian thali, 440 rupees). "
                "Recommend one option in one short sentence."
            ),
            tools=[],
            instructions=(
                "Use only the synthetic options in the prompt. Do not claim this is "
                "real restaurant or availability information."
            ),
        )
        self.assertIsInstance(turn.output_text, str)
        self.assertTrue(turn.output_text.strip())
        self.assertFalse(turn.function_calls)
