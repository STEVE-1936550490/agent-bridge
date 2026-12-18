"""Responses upstream adapter for the independent Messages gateway.

Use the validated chat representation for the common client protocol. Never
forward the caller's arbitrary request fields, identity or server-side state.
"""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from typing import Any

from ..gateway_errors import GatewayError
from .anthropic import invalid_response, tool_input

Payload = dict[str, Any]


def _input(messages: list[Payload]) -> list[Payload]:
    items: list[Payload] = []
    for message in messages:
        role, content = message["role"], message["content"]
        if role == "tool":
            items.append(
                {
                    "type": "function_call_output",
                    "call_id": message["tool_call_id"],
                    "output": content,
                }
            )
            continue
        if content is not None:
            if isinstance(content, list):
                content = [
                    (
                        {"type": "input_image", "image_url": p["image_url"]["url"]}
                        if p["type"] == "image_url"
                        else {"type": "input_text", "text": p["text"]}
                    )
                    for p in content
                ]
            items.append({"role": role, "content": content})
        for call in message.get("tool_calls", []):
            # The fc_ item ID is not the call_ ID that joins calls and results.
            items.append({"type": "function_call", "call_id": call["id"], **call["function"]})
    return items


def to_responses_request(chat: Payload) -> Payload:
    if chat.get("stop"):
        raise GatewayError("stop_sequences unsupported by Responses API")
    body: Payload = {
        "model": chat["model"],
        "input": _input(chat["messages"]),
        "store": False,
        "stream": chat["stream"],
        # Claude's connection check can request just one token. Responses
        # requires at least 16. Always send a real request, even for probes.
        "max_output_tokens": max(16, chat["max_completion_tokens"]),
    }
    if "tools" in chat:
        body["tools"] = [
            {"type": "function", "strict": False, **t["function"]} for t in chat["tools"]
        ]
    if "tool_choice" in chat:
        choice = chat["tool_choice"]
        if isinstance(choice, dict):
            choice = {"type": "function", "name": choice["function"]["name"]}
        body["tool_choice"] = choice
    for key in ("parallel_tool_calls", "temperature", "top_p"):
        if key in chat:
            body[key] = chat[key]
    return body


def _result(data: Payload) -> tuple[str, list[Payload], str]:
    """Only publish calls from the definitive, successfully completed output."""
    status = data.get("status")
    reason = "stop"
    if status == "incomplete":
        why = (data.get("incomplete_details") or {}).get("reason")
        if why == "max_output_tokens":
            reason = "length"
        elif why == "content_filter":
            reason = "content_filter"
        else:
            raise invalid_response()
    elif status != "completed" or data.get("error"):
        raise invalid_response()
    output = data.get("output")
    if not isinstance(output, list):
        raise invalid_response()
    text: list[str] = []
    functions = []
    for item in output:
        if item["type"] == "message":
            for part in item["content"]:
                if part["type"] == "refusal":
                    reason = "content_filter"
                    text.append(part["refusal"])
                elif part["type"] == "output_text":
                    text.append(part["text"])
                else:
                    raise invalid_response()
        elif item["type"] == "function_call":
            functions.append(item)
        elif item["type"] != "reasoning":
            raise invalid_response()
    calls = []
    if reason == "stop":
        seen = set()
        for item in functions:
            call_id, name, args = item["call_id"], item["name"], item["arguments"]
            if (
                not all(isinstance(v, str) and v for v in (call_id, name, args))
                or call_id in seen
                or item.get("status", "completed") != "completed"
            ):
                raise invalid_response()
            tool_input(args)
            seen.add(call_id)
            calls.append(
                {"id": call_id, "type": "function", "function": {"name": name, "arguments": args}}
            )
        if calls:
            reason = "tool_calls"
        elif not text:
            raise invalid_response()
    return "".join(text), calls, reason


def as_completion(data: Payload) -> Payload:
    try:
        text, calls, reason = _result(data)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError):
        raise invalid_response() from None
    return {
        "choices": [{"finish_reason": reason, "message": {"content": text, "tool_calls": calls}}],
        "usage": data.get("usage"),
    }


async def response_chunks(events: AsyncIterable[Payload]) -> AsyncIterator[Payload]:
    """Stream live text, but withhold tool calls until the terminal event.

    The terminal event includes full arguments, even for interleaved functions.
    Only that snapshot can rule out a truncated, filtered or failed tool call.
    """
    sent: list[str] = []
    async for event in events:
        kind = event["type"]
        if kind in ("response.output_text.delta", "response.refusal.delta"):
            delta = event["delta"]
            if not isinstance(delta, str):
                raise invalid_response()
            sent.append(delta)
            yield {"choices": [{"delta": {"content": delta}}]}
        elif kind in ("response.completed", "response.incomplete"):
            final = event["response"]
            if kind != "response." + final["status"]:
                raise invalid_response()
            text, calls, reason = _result(final)
            prefix = "".join(sent)
            if not text.startswith(prefix):
                raise invalid_response()
            tail = {
                "content": text[len(prefix) :],
                "tool_calls": [dict(call, index=i) for i, call in enumerate(calls)],
            }
            yield {
                "choices": [{"delta": tail, "finish_reason": reason}],
                "usage": final.get("usage"),
            }
            return
        elif kind in ("error", "response.failed", "response.cancelled"):
            raise invalid_response()
    # Responses ends with a terminal event, not the Chat Completions [DONE] sentinel.
    raise invalid_response()
