"""Anthropic Messages ↔ Chat Completions, independent of either transport."""

from __future__ import annotations

import base64
import json
import re
import uuid
from typing import Any

from ..gateway_errors import GatewayError
from ..observability import TokenUsage


def _check(valid: object, message: str = "Invalid message content") -> None:
    if not valid:
        raise GatewayError(message)


def _blocks(value: object) -> list[dict[str, Any]]:
    if isinstance(value, str):
        return [{"type": "text", "text": value}]
    if isinstance(value, list) and all(isinstance(part, dict) for part in value):
        return value
    raise GatewayError("Expected text or an array of content blocks")


def _text(block: dict[str, Any]) -> str:
    text = block.get("text")
    if block.get("type") != "text" or not isinstance(text, str):
        raise GatewayError("Expected a text block")
    return text


def _image(block: dict[str, Any]) -> dict[str, Any]:
    source = block.get("source")
    if not isinstance(source, dict):
        raise GatewayError("Missing image source")
    if source.get("type") == "base64":
        media, data = source.get("media_type"), source.get("data")
        _check(
            media in ("image/jpeg", "image/png", "image/gif", "image/webp"),
            "Unsupported image type",
        )
        if not isinstance(data, str) or not data:
            raise GatewayError("Missing image data")
        try:
            base64.b64decode(data, validate=True)
        except ValueError:
            raise GatewayError("Invalid base64 image") from None
        url = f"data:{media};base64,{data}"
    elif source.get("type") == "url":
        url = source.get("url", "")
        _check(
            isinstance(url, str) and url.startswith(("http://", "https://")), "Invalid image URL"
        )
    else:
        raise GatewayError("Unsupported image source")
    return {"type": "image_url", "image_url": {"url": url}}


def _name(value: object) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", value):
        raise GatewayError("Invalid tool name")
    return value


def _tool_settings(body: dict[str, Any], chat: dict[str, Any]) -> None:
    tools = body.get("tools", [])
    _check(isinstance(tools, list), "Invalid tools")
    functions = []
    names = set()
    for tool in tools:
        _check(
            isinstance(tool, dict) and tool.get("type", "custom") == "custom",
            "Only client-defined function tools are supported",
        )
        name = _name(tool.get("name"))
        schema = tool.get("input_schema")
        description = tool.get("description", "")
        _check(
            name not in names and isinstance(schema, dict) and isinstance(description, str),
            "Invalid tool description or schema, or duplicate name",
        )
        names.add(name)
        function = {"name": name, "description": description, "parameters": schema}
        if "strict" in tool:
            _check(isinstance(tool["strict"], bool), "Invalid tool strict mode")
            function["strict"] = tool["strict"]
        functions.append({"type": "function", "function": function})
    if functions:
        chat["tools"] = functions

    if "tool_choice" not in body:
        return
    choice = body["tool_choice"]
    _check(isinstance(choice, dict), "Invalid tool_choice")
    kind = choice.get("type")
    _check(functions or kind == "none", "tool_choice requires tools")
    if kind == "tool":
        name = _name(choice.get("name"))
        _check(name in names, "Unknown tool_choice")
        chat["tool_choice"] = {"type": "function", "function": {"name": name}}
    elif kind in ("auto", "any", "none"):
        chat["tool_choice"] = "required" if kind == "any" else kind
    else:
        raise GatewayError("Unknown tool_choice")
    if "disable_parallel_tool_use" in choice:
        disabled = choice["disable_parallel_tool_use"]
        _check(isinstance(disabled, bool), "Invalid disable_parallel_tool_use")
        chat["parallel_tool_calls"] = not disabled


def _tool_result(
    block: dict[str, Any], pending: set[str], images: list[dict[str, Any]]
) -> dict[str, Any]:
    call_id = block.get("tool_use_id")
    if not isinstance(call_id, str) or call_id not in pending:
        raise GatewayError("Unmatched or duplicate tool_result")
    pending.remove(call_id)
    _check(block.get("status", "completed") in ("completed", "failed"), "Incomplete tool_result")
    _check(isinstance(block.get("is_error", False), bool), "Invalid tool_result is_error")
    parts = []
    for item in _blocks(block.get("content", "")):
        if item.get("type") == "tool_reference":
            # ToolSearch returns references, not executable function calls.
            parts.append("Available tool: " + _name(item.get("tool_name")))
        elif item.get("type") == "image":
            # OpenAI tool messages are text-only. Follow the whole tool group with
            # one user message containing any images, labelled by originating call.
            parts.append("[image follows]")
            images.extend([{"type": "text", "text": f"Image from tool {call_id}:"}, _image(item)])
        else:
            parts.append(_text(item))
    if block.get("is_error") or block.get("status") == "failed":
        parts.insert(0, "[tool error]")
    return {"role": "tool", "tool_call_id": call_id, "content": "\n".join(parts)}


def _conversation(body: dict[str, Any], system_role: str) -> list[dict[str, Any]]:
    history = body.get("messages")
    if not isinstance(history, list) or not history:
        raise GatewayError("messages must be a non-empty array")
    messages: list[dict[str, Any]] = []
    if "system" in body:
        system = "\n".join(_text(item) for item in _blocks(body["system"]))
        if system:
            messages.append({"role": system_role, "content": system})
    pending: set[str] = set()
    for message in history:
        _check(isinstance(message, dict))
        role = message.get("role")
        _check(role in ("user", "assistant"), "Invalid message role")
        blocks = _blocks(message.get("content"))
        _check(blocks)
        parts: list[dict[str, Any]] = []
        calls: list[dict[str, Any]] = []
        if role == "assistant":
            _check(not pending, "Missing tool_result")
        for item in blocks:
            kind = item.get("type")
            if role == "user" and kind == "tool_result":
                messages.append(_tool_result(item, pending, parts))
            elif role == "assistant" and kind == "tool_use":
                call_id, arguments = item.get("id"), item.get("input")
                if (
                    not isinstance(call_id, str)
                    or not call_id
                    or call_id in pending
                    or not isinstance(arguments, dict)
                ):
                    raise GatewayError("Invalid tool_use")
                pending.add(call_id)
                calls.append(
                    {
                        "id": call_id,
                        "type": "function",
                        "function": {
                            "name": _name(item.get("name")),
                            "arguments": json.dumps(arguments),
                        },
                    }
                )
            elif kind == "text":
                parts.append({"type": "text", "text": _text(item)})
            elif role == "user" and kind == "image":
                parts.append(_image(item))
            elif role == "assistant" and kind in ("thinking", "redacted_thinking"):
                continue
            else:
                raise GatewayError("Unsupported content block for message role")
        if role == "user":
            _check(not pending, "Missing tool_result")
        if parts or calls:
            content = (
                parts
                if any(p["type"] == "image_url" for p in parts)
                else "\n".join(p["text"] for p in parts) if parts else None
            )
            record = {"role": role, "content": content}
            if calls:
                record["tool_calls"] = calls
            messages.append(record)
    _check(not pending, "Missing tool_result")
    _check(any(m["role"] == "user" for m in messages), "Missing user message")
    return messages


def to_chat_request(
    body: dict[str, Any],
    model: str,
    *,
    counting: bool = False,
    max_tokens_field: str = "max_completion_tokens",
) -> dict[str, Any]:
    reasoning = model.startswith(("gpt-5", "gpt-6", "o1", "o3", "o4"))
    chat: dict[str, Any] = {
        "model": model,
        "messages": _conversation(body, "developer" if reasoning else "system"),
    }
    _tool_settings(body, chat)
    if counting:
        return chat
    maximum = body.get("max_tokens")
    _check(type(maximum) is int and maximum > 0, "max_tokens must be a positive integer")
    chat[max_tokens_field] = maximum
    stream = body.get("stream", False)
    _check(isinstance(stream, bool), "stream must be a boolean")
    chat["stream"] = stream
    if stream:
        chat["stream_options"] = {"include_usage": True}
    for name in ("temperature", "top_p"):
        if name in body:
            value = body[name]
            _check(type(value) in (int, float) and 0 <= value <= 1, "Invalid sampling parameter")
            if not reasoning:
                chat[name] = value
    stops = body.get("stop_sequences", [])
    _check(
        isinstance(stops, list)
        and len(stops) <= 4
        and all(isinstance(s, str) and s for s in stops),
        "Expected at most four non-empty stop sequences",
    )
    if stops:
        _check(not reasoning, "stop_sequences unsupported by this reasoning model")
        chat["stop"] = stops
    return chat


def message_id() -> str:
    return f"msg_{uuid.uuid4().hex[:24]}"


def usage_fields(usage: TokenUsage) -> dict[str, Any]:
    return {"input_tokens": usage.input_tokens or 0, "output_tokens": usage.output_tokens or 0}


def invalid_response() -> GatewayError:
    return GatewayError("Invalid response from model provider", 502, "api_error")


def _reject_constant(value: str) -> None:
    raise ValueError("Non-finite JSON number")


def load_json(value: str | bytes) -> Any:
    return json.loads(value, parse_constant=_reject_constant)


def stop_reason(reason: str, *, refused: bool = False) -> str:
    if refused or reason == "content_filter":
        return "refusal"
    if reason == "stop":
        return "end_turn"
    if reason == "length":
        return "max_tokens"
    if reason == "tool_calls":
        return "tool_use"
    raise invalid_response()


def tool_input(raw: str) -> dict[str, Any]:
    try:
        parsed = load_json(raw)
    except (ValueError, TypeError, RecursionError):
        raise invalid_response() from None
    if not isinstance(parsed, dict):
        raise invalid_response()
    return parsed


def to_message(data: dict[str, Any], alias: str, usage: TokenUsage) -> dict[str, Any]:
    try:
        choice = data["choices"][0]
        message = choice["message"]
        refusal = message.get("refusal")
        text = message.get("content") or refusal
        if text and not isinstance(text, str):
            raise invalid_response()
        content = [{"type": "text", "text": text}] if text else []
        reason = stop_reason(choice["finish_reason"], refused=bool(refusal))
        # On a length limit or refusal, partial arguments must not become a tool request.
        calls = [] if reason in ("max_tokens", "refusal") else message.get("tool_calls") or []
        for call in calls:
            fn = call["function"]
            if not all(isinstance(v, str) and v for v in (call["id"], fn["name"])):
                raise invalid_response()
            content.append(
                {
                    "type": "tool_use",
                    "id": call["id"],
                    "name": fn["name"],
                    "input": tool_input(fn["arguments"]),
                }
            )
        if (reason == "tool_use") != bool(calls):
            raise invalid_response()
        return {
            "id": message_id(),
            "type": "message",
            "role": "assistant",
            "model": alias,
            "content": content,
            "stop_reason": reason,
            "stop_sequence": None,
            "usage": usage_fields(usage),
        }
    except (KeyError, IndexError, TypeError, AttributeError):
        raise invalid_response() from None
