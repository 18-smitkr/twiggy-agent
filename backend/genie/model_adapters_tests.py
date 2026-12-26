import json
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from genie.model_adapters import (
    ModelAdapterError,
    ModelToolResult,
    OpenAIResponsesAdapter,
    openai_response_tools,
)
from genie.mcp_client import MCPTool


def response_item(**values):
    return SimpleNamespace(**values)


class OpenAIResponsesAdapterTests(TestCase):
    def setUp(self):
        self.client = SimpleNamespace(responses=SimpleNamespace(create=Mock()))
        self.adapter = OpenAIResponsesAdapter(
            self.client, model="gpt-test", timeout_seconds=9
        )

    def test_parses_function_call_arguments_and_response_id(self):
        self.client.responses.create.return_value = SimpleNamespace(
            id="resp_synthetic",
            output=[response_item(
                type="function_call",
                name="search_restaurants",
                arguments='{"city":"Synthetic City"}',
                call_id="call_synthetic",
            )],
            output_text=None,
        )
        turn = self.adapter.start(
            model_input="Find synthetic restaurants.",
            tools=[],
            instructions="Follow trusted rules.",
        )
        self.assertEqual(turn.continuation_id, "resp_synthetic")
        self.assertEqual(turn.function_calls[0].name, "search_restaurants")
        self.assertEqual(turn.function_calls[0].arguments, {"city": "Synthetic City"})
        self.assertEqual(turn.function_calls[0].call_id, "call_synthetic")

    def test_rejects_invalid_function_arguments_without_returning_raw_text(self):
        self.client.responses.create.return_value = SimpleNamespace(
            id="resp_synthetic",
            output=[response_item(
                type="function_call",
                name="search_restaurants",
                arguments="sensitive provider detail",
                call_id="call_synthetic",
            )],
            output_text=None,
        )
        with self.assertRaises(ModelAdapterError) as caught:
            self.adapter.start(model_input="Search.", tools=[], instructions="Safe.")
        self.assertNotIn("sensitive provider detail", str(caught.exception))

    def test_continues_with_matching_call_id_and_previous_response(self):
        self.client.responses.create.return_value = SimpleNamespace(
            id="resp_final", output=[], output_text="Synthetic search completed."
        )
        result = self.adapter.continue_with_tool_results(
            turn=SimpleNamespace(continuation_id="resp_before"),
            results=[ModelToolResult(
                name="search_restaurants",
                call_id="call_synthetic",
                result_text=json.dumps([{"name": "Synthetic Kitchen"}]),
            )],
            tools=[],
            instructions="Follow trusted rules.",
        )
        request = self.client.responses.create.call_args.kwargs
        self.assertEqual(request["previous_response_id"], "resp_before")
        self.assertEqual(request["input"][0]["type"], "function_call_output")
        self.assertEqual(request["input"][0]["call_id"], "call_synthetic")
        self.assertEqual(result.output_text, "Synthetic search completed.")
        self.assertEqual(request["timeout"], 9)
        self.assertIs(request["parallel_tool_calls"], False)

    def test_tool_definitions_are_allowlisted_and_keep_validated_schema(self):
        tool = MCPTool(
            name="search_restaurants",
            description="Search the synthetic catalogue.",
            input_schema={
                "type": "object",
                "properties": {"city": {"type": "string"}},
                "required": ["city"],
                "x-ignored": "not sent",
            },
            access="read_only",
        )
        definitions = openai_response_tools([tool], {"search_restaurants"})
        self.assertEqual(definitions[0]["name"], "search_restaurants")
        self.assertEqual(definitions[0]["parameters"]["required"], ["city"])
        self.assertNotIn("x-ignored", definitions[0]["parameters"])
        with self.assertRaises(ModelAdapterError):
            openai_response_tools([tool], set())
