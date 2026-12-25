"""Strict validation for OpenAI-style chat completion requests."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

from .config import ModelSpec

SUPPORTED_PARAMETERS = frozenset(
    {
        "model",
        "messages",
        "temperature",
        "max_tokens",
        "stream",
        "top_p",
        "stop",
        "tools",
        "tool_choice",
        "response_format",
        "user",
    }
)
ROLES = frozenset({"system", "user", "assistant", "tool"})


class RequestValidationError(ValueError):
    def __init__(
        self,
        message: str,
        *,
        code: str = "invalid_request",
        status_code: int = 400,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


def _require_number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise RequestValidationError(f"'{name}' must be a number.")
    number = float(value)
    if not math.isfinite(number):
        raise RequestValidationError(f"'{name}' must be finite.")
    return number


def _validate_messages(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not raw:
        raise RequestValidationError("'messages' must be a non-empty list.")
    if len(raw) > 100:
        raise RequestValidationError("'messages' may contain at most 100 messages.")
    normalized: list[dict[str, Any]] = []
    has_user = False
    for index, message in enumerate(raw):
        if not isinstance(message, dict):
            raise RequestValidationError(f"messages[{index}] must be an object.")
        role = message.get("role")
        if role not in ROLES:
            raise RequestValidationError(
                f"messages[{index}].role must be one of system, user, assistant, tool."
            )
        if "content" not in message:
            raise RequestValidationError(f"messages[{index}] is missing 'content'.")
        content = message["content"]
        if not isinstance(content, str):
            raise RequestValidationError(
                f"messages[{index}].content must be a string; multimodal content parts are not supported."
            )
        if len(content) > 20000:
            raise RequestValidationError(
                f"messages[{index}].content exceeds 20000 characters."
            )
        if role == "user":
            if not content.strip():
                raise RequestValidationError(
                    f"messages[{index}].content must not be empty for role 'user'."
                )
            has_user = True

        allowed_keys = {"role", "content", "name"}
        if role == "assistant":
            allowed_keys.add("tool_calls")
        if role == "tool":
            allowed_keys.add("tool_call_id")
        unknown = sorted(set(message) - allowed_keys)
        if unknown:
            raise RequestValidationError(
                f"messages[{index}] has unsupported keys: {', '.join(unknown)}."
            )

        normalized_message: dict[str, Any] = {"role": role, "content": content}
        if "name" in message:
            name = message["name"]
            if not isinstance(name, str) or not 1 <= len(name) <= 64:
                raise RequestValidationError(
                    f"messages[{index}].name must be a string of 1 to 64 characters."
                )
            normalized_message["name"] = name
        if role == "tool":
            tool_call_id = message.get("tool_call_id")
            if (
                not isinstance(tool_call_id, str)
                or not 1 <= len(tool_call_id) <= 64
            ):
                raise RequestValidationError(
                    f"messages[{index}].tool_call_id must be a string of 1 to 64 characters for role 'tool'."
                )
            normalized_message["tool_call_id"] = tool_call_id
        if role == "assistant" and "tool_calls" in message:
            tool_calls = message["tool_calls"]
            if (
                not isinstance(tool_calls, list)
                or not 1 <= len(tool_calls) <= 16
                or not all(isinstance(call, dict) for call in tool_calls)
            ):
                raise RequestValidationError(
                    f"messages[{index}].tool_calls must be a list of 1 to 16 objects."
                )
            normalized_message["tool_calls"] = tool_calls
        normalized.append(normalized_message)

    if not has_user:
        raise RequestValidationError("'messages' must include at least one user message.")
    return normalized


def _validate_tools(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or len(raw) > 32:
        raise RequestValidationError("'tools' must be a list of at most 32 tool definitions.")
    tools: list[dict[str, Any]] = []
    for index, tool in enumerate(raw):
        if not isinstance(tool, dict) or set(tool) != {"type", "function"}:
            raise RequestValidationError(
                f"tools[{index}] must have exactly 'type' and 'function'."
            )
        if tool["type"] != "function":
            raise RequestValidationError(f"tools[{index}].type must be 'function'.")
        function = tool["function"]
        if not isinstance(function, dict):
            raise RequestValidationError(f"tools[{index}].function must be an object.")
        name = function.get("name")
        if not isinstance(name, str) or not 1 <= len(name) <= 64:
            raise RequestValidationError(
                f"tools[{index}].function.name must be a string of 1 to 64 characters."
            )
        tools.append(tool)
    return tools


@dataclass(frozen=True)
class ChatRequest:
    alias: str
    messages: list[dict[str, Any]]
    temperature: float | None = None
    max_tokens: int | None = None
    stream: bool = False
    top_p: float | None = None
    stop: str | list[str] | None = None
    tools: list[dict[str, Any]] | None = None
    tool_choice: Any | None = None
    response_format: dict[str, Any] | None = None
    user: str | None = None

    def cache_fields(self) -> dict[str, Any]:
        return {
            "messages": self.messages,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "top_p": self.top_p,
            "stop": self.stop,
            "tools": self.tools,
            "tool_choice": self.tool_choice,
            "response_format": self.response_format,
            "user": self.user,
        }

    def provider_options(self, model: ModelSpec) -> dict[str, Any]:
        options: dict[str, Any] = {
            "max_tokens": self.max_tokens
            if self.max_tokens is not None
            else model.default_max_tokens
        }
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.top_p is not None:
            options["top_p"] = self.top_p
        if self.stop is not None:
            options["stop"] = self.stop
        if self.tools is not None:
            options["tools"] = self.tools
        if self.tool_choice is not None:
            options["tool_choice"] = self.tool_choice
        if self.response_format is not None:
            options["response_format"] = self.response_format
        if self.user is not None:
            options["user"] = self.user
        return options


def validate_chat_request(payload: Mapping[str, Any]) -> ChatRequest:
    unknown = sorted(set(payload) - SUPPORTED_PARAMETERS)
    if unknown:
        raise RequestValidationError(
            "Unsupported parameter(s): "
            + ", ".join(unknown)
            + ". Supported: "
            + ", ".join(sorted(SUPPORTED_PARAMETERS))
            + "."
        )

    alias = payload.get("model")
    if not isinstance(alias, str) or not 1 <= len(alias) <= 64:
        raise RequestValidationError("'model' must be a string of 1 to 64 characters.")

    messages = _validate_messages(payload.get("messages"))

    temperature = None
    if "temperature" in payload and payload["temperature"] is not None:
        temperature = _require_number(payload["temperature"], "temperature")
        if not 0.0 <= temperature <= 2.0:
            raise RequestValidationError("'temperature' must be between 0 and 2.")

    max_tokens = None
    if "max_tokens" in payload and payload["max_tokens"] is not None:
        raw_max = payload["max_tokens"]
        if isinstance(raw_max, bool) or not isinstance(raw_max, int):
            raise RequestValidationError("'max_tokens' must be an integer.")
        if not 1 <= raw_max <= 4096:
            raise RequestValidationError("'max_tokens' must be between 1 and 4096.")
        max_tokens = raw_max

    stream = False
    if "stream" in payload and payload["stream"] is not None:
        if not isinstance(payload["stream"], bool):
            raise RequestValidationError("'stream' must be a boolean.")
        stream = payload["stream"]

    top_p = None
    if "top_p" in payload and payload["top_p"] is not None:
        top_p = _require_number(payload["top_p"], "top_p")
        if not 0.0 < top_p <= 1.0:
            raise RequestValidationError("'top_p' must be greater than 0 and at most 1.")

    stop: str | list[str] | None = None
    if "stop" in payload and payload["stop"] is not None:
        raw_stop = payload["stop"]
        if isinstance(raw_stop, str):
            if not 1 <= len(raw_stop) <= 100:
                raise RequestValidationError("'stop' must be 1 to 100 characters.")
            stop = raw_stop
        elif isinstance(raw_stop, list):
            if not 1 <= len(raw_stop) <= 4 or not all(
                isinstance(item, str) and 1 <= len(item) <= 100 for item in raw_stop
            ):
                raise RequestValidationError(
                    "'stop' list must contain 1 to 4 strings of 1 to 100 characters."
                )
            stop = list(raw_stop)
        else:
            raise RequestValidationError("'stop' must be a string or a list of strings.")

    tools = None
    if "tools" in payload and payload["tools"] is not None:
        tools = _validate_tools(payload["tools"])

    tool_choice = None
    if "tool_choice" in payload and payload["tool_choice"] is not None:
        raw_choice = payload["tool_choice"]
        if isinstance(raw_choice, str):
            if raw_choice not in {"none", "auto", "required"}:
                raise RequestValidationError(
                    "'tool_choice' must be 'none', 'auto', 'required', or an object."
                )
            tool_choice = raw_choice
        elif isinstance(raw_choice, dict):
            if not isinstance(raw_choice.get("type"), str) or not raw_choice["type"]:
                raise RequestValidationError(
                    "'tool_choice' object must include a non-empty 'type'."
                )
            tool_choice = raw_choice
        else:
            raise RequestValidationError(
                "'tool_choice' must be a string or an object."
            )

    response_format = None
    if "response_format" in payload and payload["response_format"] is not None:
        raw_format = payload["response_format"]
        if not isinstance(raw_format, dict):
            raise RequestValidationError("'response_format' must be an object.")
        if raw_format.get("type") not in {"text", "json_object", "json_schema"}:
            raise RequestValidationError(
                "'response_format.type' must be text, json_object, or json_schema."
            )
        response_format = raw_format

    user = None
    if "user" in payload and payload["user"] is not None:
        raw_user = payload["user"]
        if not isinstance(raw_user, str) or not 1 <= len(raw_user) <= 128:
            raise RequestValidationError("'user' must be a string of 1 to 128 characters.")
        user = raw_user

    return ChatRequest(
        alias=alias,
        messages=messages,
        temperature=temperature,
        max_tokens=max_tokens,
        stream=stream,
        top_p=top_p,
        stop=stop,
        tools=tools,
        tool_choice=tool_choice,
        response_format=response_format,
        user=user,
    )
