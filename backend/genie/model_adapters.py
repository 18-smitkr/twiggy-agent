"""Provider-neutral model turns with manually dispatched function calls."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Protocol


class ModelAdapterError(RuntimeError):
    """A provider response could not be represented as a safe model turn."""


@dataclass(frozen=True)
class ModelFunctionCall:
    name: Any
    arguments: Any
    call_id: Any


@dataclass(frozen=True)
class ModelToolResult:
    name: str
    call_id: str
    result_text: str
    is_error: bool = False


@dataclass(frozen=True)
class ModelTurn:
    continuation_id: Any
    output_text: Any
    function_calls: tuple[ModelFunctionCall, ...]


class ModelAdapter(Protocol):
    """Minimal interface used by Genie for one provider-independent turn."""

    def start(
        self,
        *,
        model_input: str | list[dict[str, str]],
        tools: list[dict[str, Any]],
        instructions: str,
    ) -> ModelTurn: ...

    def continue_with_tool_results(
        self,
        *,
        turn: ModelTurn,
        results: list[ModelToolResult],
        tools: list[dict[str, Any]],
        instructions: str,
    ) -> ModelTurn: ...


def _value(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _parse_gemini_turn(response: Any) -> ModelTurn:
    steps = _value(response, "steps", []) or []
    calls = []
    for step in steps:
        if _value(step, "type") != "function_call":
            continue
        call = _value(step, "function_call") or step
        arguments = _value(call, "arguments")
        if arguments is None:
            arguments = _value(call, "args")
        calls.append(ModelFunctionCall(
            name=_value(call, "name"),
            arguments=arguments,
            call_id=_value(call, "id"),
        ))
    return ModelTurn(
        continuation_id=_value(response, "id"),
        output_text=_value(response, "output_text"),
        function_calls=tuple(calls),
    )


class GeminiModelAdapter:
    def __init__(self, client: Any, *, model: str, timeout_seconds: float):
        self.client = client
        self.model = model
        self.timeout_seconds = timeout_seconds

    def start(self, *, model_input, tools, instructions) -> ModelTurn:
        if isinstance(model_input, list):
            model_input = [
                {
                    "type": "user_input" if item["role"] == "user" else "model_output",
                    "content": [{"type": "text", "text": item["content"]}],
                }
                for item in model_input
            ]
        response = self.client.interactions.create(
            model=self.model,
            input=model_input,
            tools=tools,
            system_instruction=instructions,
            timeout=self.timeout_seconds,
        )
        return _parse_gemini_turn(response)

    def continue_with_tool_results(self, *, turn, results, tools, instructions) -> ModelTurn:
        function_results = []
        for result in results:
            function_result = {
                "type": "function_result",
                "name": result.name,
                "call_id": result.call_id,
                "result": [{"type": "text", "text": result.result_text}],
            }
            if result.is_error:
                function_result["is_error"] = True
            function_results.append(function_result)
        response = self.client.interactions.create(
            model=self.model,
            input=function_results,
            previous_interaction_id=turn.continuation_id,
            tools=tools,
            system_instruction=instructions,
            timeout=self.timeout_seconds,
        )
        return _parse_gemini_turn(response)


class OpenAIResponsesAdapter:
    def __init__(self, client: Any, *, model: str, timeout_seconds: float):
        self.client = client
        self.model = model
        self.timeout_seconds = timeout_seconds

    def start(self, *, model_input, tools, instructions) -> ModelTurn:
        response = self.client.responses.create(
            model=self.model,
            input=model_input,
            instructions=instructions,
            tools=tools,
            timeout=self.timeout_seconds,
            parallel_tool_calls=False,
        )
        return self._parse_response(response)

    def continue_with_tool_results(self, *, turn, results, tools, instructions) -> ModelTurn:
        if not isinstance(turn.continuation_id, str) or not turn.continuation_id:
            raise ModelAdapterError("Model returned function calls without a continuation ID.")
        function_outputs = [
            {
                "type": "function_call_output",
                "call_id": result.call_id,
                "output": result.result_text,
            }
            for result in results
        ]
        response = self.client.responses.create(
            model=self.model,
            previous_response_id=turn.continuation_id,
            input=function_outputs,
            instructions=instructions,
            tools=tools,
            timeout=self.timeout_seconds,
            parallel_tool_calls=False,
        )
        return self._parse_response(response)

    @staticmethod
    def _parse_response(response: Any) -> ModelTurn:
        output = _value(response, "output", [])
        if not isinstance(output, (list, tuple)):
            raise ModelAdapterError("Model returned an invalid response shape.")
        calls = []
        for item in output:
            if _value(item, "type") != "function_call":
                continue
            raw_arguments = _value(item, "arguments")
            try:
                arguments = json.loads(raw_arguments) if isinstance(raw_arguments, str) else raw_arguments
            except (json.JSONDecodeError, TypeError):
                raise ModelAdapterError("Model returned invalid function arguments.") from None
            if not isinstance(arguments, dict):
                raise ModelAdapterError("Model returned invalid function arguments.")
            calls.append(ModelFunctionCall(
                name=_value(item, "name"),
                arguments=arguments,
                call_id=_value(item, "call_id"),
            ))
        return ModelTurn(
            continuation_id=_value(response, "id"),
            output_text=_value(response, "output_text"),
            function_calls=tuple(calls),
        )


def openai_response_tools(discovered: list[Any], allowed_names: set[str]) -> list[dict[str, Any]]:
    """Convert only discovered, allowlisted MCP schemas to Responses functions."""
    tools = []
    schema_keys = {"type", "properties", "required", "description", "enum", "items", "additionalProperties"}
    for tool in discovered:
        name = _value(tool, "name")
        if name not in allowed_names:
            raise ModelAdapterError("Cannot declare an unknown commerce tool to the model.")
        input_schema = _value(tool, "input_schema") or _value(tool, "inputSchema")
        if not isinstance(input_schema, dict):
            raise ModelAdapterError("MCP tool schema is invalid.")
        tools.append({
            "type": "function",
            "name": name,
            "description": _value(tool, "description", "") or "",
            "parameters": {key: value for key, value in input_schema.items() if key in schema_keys},
            "strict": False,
        })
    return tools
