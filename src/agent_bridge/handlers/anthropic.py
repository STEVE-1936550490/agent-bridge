"""Request parsing, routing and response handling for the Messages API."""

import json
import math
from typing import Any

import aiohttp
from aiohttp import web

from ..gateway_config import OPENAI_BASE_URL
from ..gateway_errors import GatewayError
from ..observability import (
    APP_CONFIG,
    REQ_MODEL,
    REQ_REQUEST_ID,
    REQ_STREAM_STATE,
    REQ_TOKEN_USAGE,
    TokenUsage,
)
from ..providers.openai_chat import SESSION, model_request
from ..transformers.anthropic import invalid_response, load_json, to_chat_request, to_message
from ..transformers.anthropic_stream import AnthropicStream
from ..transformers.gateway_responses import as_completion, to_responses_request


async def _read(request: web.Request, *, counting: bool = False) -> tuple[str, dict[str, Any]]:
    try:
        body = await request.json(loads=load_json)
    except (ValueError, LookupError, RecursionError):
        raise GatewayError("Invalid JSON request") from None
    if not isinstance(body, dict):
        raise GatewayError("Expected a JSON object")
    alias = body.get("model")
    if not isinstance(alias, str) or not alias:
        raise GatewayError("Expected model name")
    config = request.app[APP_CONFIG]
    models = config.models
    if alias in models:
        model = models[alias]
    elif alias in models.values():
        model = alias
    else:
        raise GatewayError("Unknown model", 404, "not_found_error")
    request[REQ_MODEL] = model
    responses = config.api_for(model) == "openai_responses"
    chat = to_chat_request(
        body,
        model,
        counting=counting,
        max_tokens_field="max_completion_tokens" if responses else config.max_tokens_field,
    )
    if responses and not counting:
        return alias, to_responses_request(chat)
    if (
        config.base_url == OPENAI_BASE_URL
        and model.startswith(("gpt-5", "gpt-6"))
        and chat.get("max_completion_tokens") == 1
        and not chat.get("stream")
        and not chat.get("tools")
    ):
        # The one-token availability probe is below OpenAI's accepted budget.
        chat["max_completion_tokens"] = 16
    return alias, chat


async def count_tokens(request: web.Request) -> web.Response:
    _, chat = await _read(request, counting=True)
    # Chat Completions has no native token-count endpoint. Exclude base64 bytes
    # from the text heuristic, and budget separately for each image.
    image_budget = 0
    for message in chat["messages"]:
        if isinstance(message["content"], list):
            for part in message["content"]:
                if part["type"] == "image_url":
                    image_budget += 1000
                    part.pop("image_url")
    size = len(json.dumps(chat, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    estimate = math.ceil(size / 4) + image_budget
    request[REQ_TOKEN_USAGE] = TokenUsage(source="estimated", input_tokens=estimate)
    return web.json_response(
        {"input_tokens": estimate}, headers={"X-Token-Count-Source": "estimated"}
    )


async def _stream(
    request: web.Request, upstream: aiohttp.ClientResponse, alias: str, *, responses: bool
) -> web.StreamResponse:
    if upstream.content_type != "text/event-stream":
        raise invalid_response()
    request_id = request[REQ_REQUEST_ID]
    response = web.StreamResponse(
        headers={
            "Content-Type": "text/event-stream",
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "request-id": request_id,
            "X-Request-ID": request_id,
        }
    )
    await response.prepare(request)
    stream = AnthropicStream(alias)

    async def send(item: dict[str, Any]) -> None:
        await response.write(f"event: {item['type']}\ndata: {json.dumps(item)}\n\n".encode())

    try:
        async for item in stream.events(upstream.content, responses=responses):
            await send(item)
        request[REQ_STREAM_STATE] = "complete"
    except ConnectionResetError:
        raise
    except (
        GatewayError,
        ValueError,
        TypeError,
        AttributeError,
        IndexError,
        KeyError,
        RecursionError,
        aiohttp.ClientError,
        TimeoutError,
    ):
        request[REQ_STREAM_STATE] = "error"
        await send(invalid_response().payload(request_id))
    finally:
        request[REQ_TOKEN_USAGE] = stream.usage
    await response.write_eof()
    return response


async def messages(request: web.Request) -> web.StreamResponse:
    alias, payload = await _read(request)
    config = request.app[APP_CONFIG]
    responses = config.api_for(payload["model"]) == "openai_responses"
    async with model_request(request.app[SESSION], config, payload) as response:
        if payload["stream"]:
            return await _stream(request, response, alias, responses=responses)
        try:
            data = await response.json(content_type=None, loads=load_json)
        except (ValueError, LookupError, RecursionError):
            raise invalid_response() from None
        if not isinstance(data, dict):
            raise invalid_response()
        if responses:
            data = as_completion(data)
        usage = TokenUsage.from_usage_dict(data.get("usage"))
        request[REQ_TOKEN_USAGE] = usage
        return web.json_response(to_message(data, alias, usage))
