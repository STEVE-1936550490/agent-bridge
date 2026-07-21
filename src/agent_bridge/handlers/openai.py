"""OpenAI protocol handler for AgentBridge."""

import json
import logging
import time
import uuid
from typing import TYPE_CHECKING

from aiohttp import web

from ..config import Config
from ..observability import (
    REQ_CLIENT_PROTOCOL,
    REQ_MODEL,
    REQ_PROVIDER_PROTOCOL,
    REQ_STREAM_STATE,
    REQ_TOKEN_USAGE,
    TokenUsage,
    build_token_warning_text,
    evaluate_token_warning,
)
from ..image_utils import compress_data_url, is_data_url_image
from ..parsers.glm import ContentType, OpenAIStreamParser
from ..transformers.codex import CodexResponseBuilder, CodexTransformer
from ..transformers.responses import ResponsesTransformer

if TYPE_CHECKING:
    import aiohttp

logger = logging.getLogger(__name__)


class OpenAIHandler:
    """
    Handle OpenAI-format requests and transform GLM responses.

    This handler:
    1. Receives OpenAI-format requests from clients
    2. Forwards to GLM upstream platform
    3. Parses GLM's non-standard streaming format
    4. Transforms to Codex-compatible response format
    """

    def __init__(self, config: Config) -> None:
        self.config = config
        self.upstream_url = config.upstream.base_url.rstrip("/")
        self.api_key = config.upstream.api_key
        # Resolve the active provider's reasoning mode so per-request handlers
        # know how to translate Codex reasoning effort into upstream fields.
        try:
            self.reasoning_mode = config.get_provider().reasoning_mode
        except ValueError:
            self.reasoning_mode = "passthrough"

    def _prepare_upstream_request(
        self, client_request: web.Request, body: dict
    ) -> tuple[str, dict, dict]:
        """
        Prepare request for upstream GLM platform.

        Args:
            client_request: Original client request
            body: Request body from client

        Returns:
            Tuple of (url, headers, payload)
        """
        url = f"{self.upstream_url}/chat/completions"

        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

        # Ensure stream is enabled for proper parsing
        # GLM must stream to separate reasoning from content
        payload = {key: value for key, value in body.items() if value is not None}
        payload["stream"] = True
        # Ask OpenAI-compatible providers to emit token usage on the final
        # streaming chunk. Providers that ignore this field are unaffected.
        payload.setdefault("stream_options", {})["include_usage"] = True

        # Normalise message roles for upstream providers.
        # Codex/OpenAI reasoning models use the ``developer`` role (introduced
        # for o1/o3/gpt-5) as a system-level instruction channel. Most non-OpenAI
        # Chat Completions providers (GLM, Qwen, etc.) only accept the classic
        # roles ['system', 'assistant', 'user', 'tool', 'function'] and reject
        # ``developer`` with a 400 error. Map ``developer`` -> ``system``
        # because they are semantically equivalent and ``system`` is
        # universally supported.
        self._normalize_message_roles(payload.get("messages"))

        # Compress large inline images (data URLs) so the request body stays
        # within upstream gateway limits.  This prevents 401/413 errors caused
        # by oversized base64 image payloads.
        self._compress_inline_images(payload.get("messages"))

        # Repair broken tool-call / tool-response pairing.
        # Codex sometimes sends a conversation history where an assistant
        # tool_calls message is not followed by the matching tool
        # response (e.g. after history truncation or an interrupted turn).
        # Most upstream providers (MOMA, Kimi, Qwen …) strictly require every
        # tool_call_id to have a corresponding tool message and reject
        # the whole request with HTTP 400 otherwise.  We backfill placeholder
        # tool messages so the request is always structurally valid.
        self._repair_tool_call_messages(payload.get("messages"))

        return url, headers, payload

    @staticmethod
    def _repair_tool_call_messages(messages: list[dict] | None) -> None:
        """Backfill missing tool response messages in place.

        OpenAI Chat Completions (and most compatible upstreams) require that
        every assistant message containing tool_calls is immediately
        followed by a tool message for *each* tool_call_id.

        Codex occasionally sends a history where this invariant is broken —
        for instance when the conversation is truncated or a tool call was
        interrupted.  Instead of letting the upstream reject the whole request
        with HTTP 400, we insert synthetic tool messages with a neutral
        placeholder body right after the offending assistant message.

        The placeholder is designed to be informative yet harmless:
        "[no tool output]".
        """
        if not isinstance(messages, list):
            return

        # Collect the set of tool_call_ids that already have a tool response.
        answered_ids: set[str] = set()
        for msg in messages:
            if (
                isinstance(msg, dict)
                and msg.get("role") == "tool"
                and isinstance(msg.get("tool_call_id"), str)
            ):
                answered_ids.add(msg["tool_call_id"])

        # Walk through messages; whenever we find an assistant message with
        # tool_calls whose ids are not all answered, insert placeholder tool
        # messages right after it.
        insertions: list[tuple[int, list[dict]]] = []
        for i, msg in enumerate(messages):
            if not isinstance(msg, dict):
                continue
            if msg.get("role") != "assistant":
                continue
            tool_calls = msg.get("tool_calls")
            if not isinstance(tool_calls, list) or not tool_calls:
                continue

            missing: list[dict] = []
            for tc in tool_calls:
                if not isinstance(tc, dict):
                    continue
                tc_id = tc.get("id")
                if isinstance(tc_id, str) and tc_id not in answered_ids:
                    missing.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc_id,
                            "content": "[no tool output]",
                        }
                    )
            if missing:
                insertions.append((i + 1, missing))

        # Apply insertions in reverse order so indices stay valid.
        for idx, new_msgs in reversed(insertions):
            messages[idx:idx] = new_msgs

    @staticmethod
    def _normalize_message_roles(messages: list[dict] | None) -> None:
        """Rewrite message roles that upstream providers may reject in place.

        Currently maps the OpenAI ``developer`` role to ``system`` because
        reasoning-capable Codex clients send ``developer`` for system
        instructions, while non-OpenAI Chat Completions providers (GLM, Qwen,
        and most others) only recognise ``system``.
        """
        if not isinstance(messages, list):
            return
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "developer":
                message["role"] = "system"

    def _compress_inline_images(self, messages: list[dict] | None) -> None:
        """Downscale and re-encode large inline base64 images in messages.

        Codex sends images as ``data:image/...;base64,...`` data URLs that can
        be several megabytes.  Some upstream gateways reject these oversized
        bodies with a 401/413 error.  When image compression is enabled in the
        config, each inline image is downscaled and re-encoded before being
        forwarded upstream.
        """
        if not isinstance(messages, list):
            return
        img_cfg = self.config.image_compression
        if not img_cfg.enabled:
            return
        for message in messages:
            if not isinstance(message, dict):
                continue
            content = message.get("content")
            if not isinstance(content, list):
                continue
            for part in content:
                if not isinstance(part, dict) or part.get("type") != "image_url":
                    continue
                image_url_obj = part.get("image_url")
                if isinstance(image_url_obj, dict):
                    url = image_url_obj.get("url")
                    if is_data_url_image(url):
                        image_url_obj["url"] = compress_data_url(
                            url,
                            max_dim=img_cfg.max_dim,
                            quality=img_cfg.quality,
                        )

    @staticmethod
    def _extract_reasoning_effort(body: dict) -> str | None:
        """Extract the reasoning effort the client requested, if any.

        Codex sends ``reasoning: {"effort": "..."}`` in Responses API requests.
        Chat Completions clients may send a top-level ``reasoning_effort``.
        """
        reasoning = body.get("reasoning")
        if isinstance(reasoning, dict):
            effort = reasoning.get("effort")
            if isinstance(effort, str):
                return effort
        effort = body.get("reasoning_effort")
        if isinstance(effort, str):
            return effort
        return None

    def _apply_reasoning_to_chat_body(self, chat_body: dict, effort: str | None) -> None:
        """Translate a client reasoning effort into upstream fields.

        - ``auto`` (default): forward ``reasoning_effort`` only when the
          upstream is the official OpenAI API.  Most third-party OpenAI-
          compatible providers (MOMA, Kimi, DeepSeek, Qwen, ...) do not
          recognise this field and reject the request with a 400 error, so
          for them the field is dropped silently.
        - ``passthrough``: always forward ``reasoning_effort`` as-is
          (OpenAI standard) regardless of the upstream.
        - ``thinking``: map low efforts to ``thinking: disabled`` and high
          efforts to ``thinking: enabled`` (GLM / Zhipu convention).
        - ``none``: do not add any reasoning field.
        """
        if effort is None:
            return
        if self.reasoning_mode == "none":
            return
        if self.reasoning_mode == "thinking":
            # GLM only supports an on/off switch, not a graded effort.
            thinking_type = "disabled" if effort in {"minimal", "low"} else "enabled"
            chat_body["thinking"] = {"type": thinking_type}
            return
        if self.reasoning_mode == "auto":
            # Only forward reasoning_effort to the official OpenAI API, which
            # is the only provider that defines this field.  Third-party
            # OpenAI-compatible providers reject unknown fields with 400.
            if self._upstream_supports_reasoning_effort():
                chat_body["reasoning_effort"] = effort
            return
        # passthrough: forward the standard OpenAI field.
        chat_body["reasoning_effort"] = effort

    def _upstream_supports_reasoning_effort(self) -> bool:
        """Return True when the upstream is the official OpenAI API.

        ``reasoning_effort`` is an OpenAI-specific field for o-series models.
        Third-party OpenAI-compatible providers (MOMA, Kimi, DeepSeek, Qwen,
        etc.) do not recognise it and may reject the request.  We only forward
        it when the provider base URL points at ``api.openai.com``.
        """
        host = self.upstream_url
        # Strip scheme and path, keep only the host portion.
        if "://" in host:
            host = host.split("://", 1)[1]
        host = host.split("/", 1)[0]
        return host == "api.openai.com" or host.endswith(".openai.com")

    def _error_response(self, message: str, status: int) -> web.Response:
        """Return an OpenAI-shaped error response."""
        return web.json_response(
            {
                "error": {
                    "message": message,
                    "type": "agent_bridge_error",
                    "code": status,
                }
            },
            status=status,
        )

    def _token_warning_text(self, usage: TokenUsage) -> str | None:
        """Compute token warning text from usage, if any warning is needed."""
        warning = evaluate_token_warning(
            usage.input_tokens,
            self.config.max_input_tokens,
            self.config.token_warning_ratio,
        )
        return build_token_warning_text(
            warning,
            usage.input_tokens,
            self.config.max_input_tokens,
        )

    async def _read_json_body(self, request: web.Request) -> dict | web.Response:
        """Read a JSON body and return a consistent error on invalid input."""
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            return self._error_response("Invalid JSON body", 400)

        if not isinstance(body, dict):
            return self._error_response("JSON body must be an object", 400)

        return body

    async def _collect_chunks(
        self,
        chunks,
        include_reasoning: bool = False,
    ) -> tuple[str, str | None, TokenUsage]:
        """Collect parsed GLM chunks into content, finish reason and usage."""
        content_parts: list[str] = []
        finish_reason: str | None = None
        usage = TokenUsage()

        async for chunk in chunks:
            if chunk.content_type == ContentType.DONE:
                if chunk.usage:
                    usage = TokenUsage.from_usage_dict(chunk.usage)
                finish_reason = chunk.finish_reason or finish_reason or "stop"
                break

            if chunk.content_type == ContentType.REASONING and not include_reasoning:
                continue

            if chunk.content:
                content_parts.append(chunk.content)
            if chunk.finish_reason:
                finish_reason = chunk.finish_reason
            if chunk.usage:
                usage = TokenUsage.from_usage_dict(chunk.usage)

        return "".join(content_parts), finish_reason or "stop", usage

    def _build_responses_json(
        self, model: str, content: str, usage: TokenUsage | None = None
    ) -> dict:
        """Build a non-streaming Responses API response."""
        transformer = ResponsesTransformer(model=model)
        completed_at = transformer.created_at
        usage_dict = {
            "input_tokens": usage.input_tokens if usage else 0,
            "output_tokens": usage.output_tokens if usage else 0,
            "total_tokens": usage.total_tokens if usage else 0,
        }
        return {
            "id": transformer.response_id,
            "object": "response",
            "created_at": transformer.created_at,
            "status": "completed",
            "background": False,
            "completed_at": completed_at,
            "error": None,
            "incomplete_details": None,
            "instructions": "",
            "model": model,
            "output": [
                {
                    "id": transformer.item_id,
                    "type": "message",
                    "status": "completed",
                    "role": "assistant",
                    "content": [
                        {
                            "type": "output_text",
                            "text": content,
                            "annotations": [],
                            "logprobs": [],
                        }
                    ],
                }
            ],
            "usage": usage_dict,
        }

    def _build_completion_json(
        self,
        model: str,
        content: str,
        finish_reason: str = "stop",
        usage: TokenUsage | None = None,
    ) -> dict:
        """Build a non-streaming legacy completions response."""
        return {
            "id": f"cmpl-{uuid.uuid4().hex[:12]}",
            "object": "text_completion",
            "created": int(time.time()),
            "model": model,
            "choices": [
                {
                    "text": content,
                    "index": 0,
                    "logprobs": None,
                    "finish_reason": finish_reason,
                }
            ],
            "usage": {
                "prompt_tokens": usage.input_tokens if usage else 0,
                "completion_tokens": usage.output_tokens if usage else 0,
                "total_tokens": usage.total_tokens if usage else 0,
            },
        }

    def _format_completion_chunk(
        self,
        completion_id: str,
        model: str,
        created: int,
        text: str,
        finish_reason: str | None = None,
    ) -> str:
        """Format one legacy completions stream chunk."""
        chunk_data = {
            "id": completion_id,
            "object": "text_completion",
            "created": created,
            "model": model,
            "choices": [
                {
                    "text": text,
                    "index": 0,
                    "logprobs": None,
                    "finish_reason": finish_reason,
                }
            ],
        }
        return f"data: {json.dumps(chunk_data)}\n\n"

    def _content_to_text(self, content) -> str:
        """Extract text from OpenAI/Codex content variants.

        Note: This method intentionally drops non-text content (images).
        Use ``_content_to_chat_content`` when multimodal content must be
        preserved for upstream forwarding.
        """
        if isinstance(content, str):
            return content

        if isinstance(content, list):
            text_parts: list[str] = []
            for item in content:
                if isinstance(item, str):
                    text_parts.append(item)
                elif isinstance(item, dict):
                    text = item.get("text") or item.get("content") or item.get("output")
                    if isinstance(text, str):
                        text_parts.append(text)
            return " ".join(text_parts)

        return ""

    @staticmethod
    def _is_multimodal_content(content) -> bool:
        """Return True if content is a list containing non-text items (e.g. images)."""
        if not isinstance(content, list):
            return False
        return any(
            isinstance(item, dict)
            and item.get("type") not in (None, "text", "input_text", "output_text")
            for item in content
        )

    def _content_to_chat_content(self, content):
        """Convert content to the Chat Completions message content format.

        - For plain strings, return as-is.
        - For multimodal lists (containing image_url / input_image etc.),
          preserve the list and normalise to Chat Completions content parts
          so images reach the upstream provider.
        - For text-only lists, flatten to a string for compatibility.
        """
        if isinstance(content, str):
            return content

        if isinstance(content, list):
            if self._is_multimodal_content(content):
                # Preserve the multimodal content list format
                result: list[dict] = []
                for item in content:
                    if isinstance(item, str):
                        result.append({"type": "text", "text": item})
                    elif isinstance(item, dict):
                        item_type = item.get("type")
                        if item_type in ("text", "input_text", "output_text"):
                            result.append({"type": "text", "text": item.get("text", "")})
                        elif item_type == "image_url":
                            # Already Chat Completions shape; forward as-is.
                            result.append(item)
                        elif item_type == "input_image":
                            # Responses API image part uses a plain string
                            # url; convert to the Chat Completions nested
                            # object expected by upstream providers.
                            url = item.get("image_url") or item.get("url") or ""
                            result.append({"type": "image_url", "image_url": {"url": url}})
                        elif item.get("text"):
                            result.append({"type": "text", "text": item["text"]})
                return result
            # Text-only list: flatten to string
            return self._content_to_text(content)

        return self._content_to_text(content)

    def _responses_tools_to_chat_tools(self, tools) -> list[dict] | None:
        """Convert Responses API function tools to Chat Completions tools."""
        if not isinstance(tools, list):
            return None

        converted_tools: list[dict] = []
        for tool in tools:
            if not isinstance(tool, dict):
                continue

            if tool.get("type") == "function" and isinstance(tool.get("function"), dict):
                converted_tools.append(tool)
                continue

            if tool.get("type") != "function":
                continue

            name = tool.get("name")
            if not isinstance(name, str) or not name:
                continue

            converted_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": tool.get("description", ""),
                        "parameters": tool.get("parameters") or {},
                    },
                }
            )

        return converted_tools or None

    def _responses_tool_choice_to_chat_tool_choice(self, tool_choice):
        """Convert Responses API tool_choice to Chat Completions shape."""
        if tool_choice in (None, "auto", "none", "required"):
            return tool_choice
        if not isinstance(tool_choice, dict):
            return None
        if tool_choice.get("type") != "function":
            return tool_choice
        name = tool_choice.get("name")
        if not isinstance(name, str) or not name:
            return None
        return {"type": "function", "function": {"name": name}}

    def _responses_input_to_messages(self, input_data) -> list[dict]:
        """Convert Responses API input into chat-completions messages."""
        if isinstance(input_data, str):
            return [{"role": "user", "content": input_data}]

        if not isinstance(input_data, list):
            return []

        converted_messages: list[dict] = []
        for item in input_data:
            if isinstance(item, str):
                converted_messages.append({"role": "user", "content": item})
                continue

            if not isinstance(item, dict):
                continue

            role = item.get("role", "user")
            item_type = item.get("type")

            if item_type == "function_call":
                name = item.get("name")
                arguments = item.get("arguments", "")
                call_id = item.get("call_id") or item.get("id")
                if isinstance(name, str) and isinstance(call_id, str):
                    converted_messages.append(
                        {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [
                                {
                                    "id": call_id,
                                    "type": "function",
                                    "function": {
                                        "name": name,
                                        "arguments": (
                                            arguments
                                            if isinstance(arguments, str)
                                            else json.dumps(arguments)
                                        ),
                                    },
                                }
                            ],
                        }
                    )
                continue

            if item_type == "function_call_output":
                call_id = item.get("call_id")
                if isinstance(call_id, str):
                    converted_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call_id,
                            "content": self._content_to_text(
                                item.get("output") or item.get("content")
                            ),
                        }
                    )
                continue

            content = item.get("content")
            if content is None and "text" in item:
                content = item.get("text")

            converted_messages.append(
                {
                    "role": role if isinstance(role, str) else "user",
                    "content": self._content_to_chat_content(content),
                }
            )

        return converted_messages

    async def handle_chat_completions(
        self, request: web.Request, session: "aiohttp.ClientSession | None"
    ) -> web.StreamResponse:
        """
        Handle /v1/chat/completions endpoint.

        Args:
            request: Client request
            session: HTTP session for upstream calls

        Returns:
            Streaming response in Codex format
        """
        if session is None:
            return self._error_response("Server not initialized", 500)

        body = await self._read_json_body(request)
        if isinstance(body, web.Response):
            return body

        # Override the client model with the provider-configured model so that
        # -p <platform> selections take effect regardless of the client profile.
        model = self.config.default_model
        body["model"] = model

        url, headers, payload = self._prepare_upstream_request(request, body)
        request[REQ_MODEL] = model
        request[REQ_CLIENT_PROTOCOL] = "openai_chat"
        request[REQ_PROVIDER_PROTOCOL] = "openai_chat"
        request[REQ_STREAM_STATE] = "streaming" if body.get("stream", False) else "buffering"
        client_wants_stream = bool(body.get("stream", False))

        logger.info("Forwarding chat request to %s", url)

        try:
            async with session.post(url, json=payload, headers=headers) as upstream_resp:
                if upstream_resp.status != 200:
                    error_body = await upstream_resp.text()
                    logger.error("Upstream error: %s - %s", upstream_resp.status, error_body)
                    return self._error_response(
                        f"Upstream error: {upstream_resp.status}: {error_body}",
                        upstream_resp.status,
                    )

                parser = OpenAIStreamParser()
                parsed_chunks = parser.parse_stream(upstream_resp)

                if not client_wants_stream:
                    content, _finish_reason, usage = await self._collect_chunks(parsed_chunks)
                    request[REQ_TOKEN_USAGE] = usage
                    warning_text = self._token_warning_text(usage)
                    if warning_text:
                        content = content + warning_text
                    builder = CodexResponseBuilder(model=model)
                    return web.json_response(builder.build_response(content=content, usage=usage))

                response = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": "text/event-stream",
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                    },
                )
                await response.prepare(request)

                transformer = CodexTransformer(
                    model=model,
                    max_input_tokens=self.config.max_input_tokens,
                    warning_ratio=self.config.token_warning_ratio,
                )
                async for sse_line in transformer.transform(parsed_chunks):
                    await response.write(sse_line.encode("utf-8"))
                request[REQ_TOKEN_USAGE] = transformer.usage

                await response.write_eof()
                return response

        except Exception as e:
            logger.exception("Error handling chat completions request")
            return self._error_response(f"Internal error: {str(e)}", 500)

    async def handle_completions(
        self, request: web.Request, session: "aiohttp.ClientSession | None"
    ) -> web.StreamResponse:
        """
        Handle /v1/completions endpoint (legacy format).

        Args:
            request: Client request
            session: HTTP session for upstream calls

        Returns:
            Streaming response in Codex format
        """
        if session is None:
            return self._error_response("Server not initialized", 500)

        body = await self._read_json_body(request)
        if isinstance(body, web.Response):
            return body

        # Convert legacy completions format to chat format
        prompt = body.get("prompt")
        if not prompt:
            return self._error_response("Missing prompt", 400)

        # Override the client model with the provider-configured model so that
        # -p <platform> selections take effect regardless of the client profile.
        # Wrap prompt in messages format for upstream
        chat_body = {
            "model": self.config.default_model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": body.get("max_tokens"),
            "temperature": body.get("temperature"),
            "stream": body.get("stream", True),
        }
        self._apply_reasoning_to_chat_body(chat_body, self._extract_reasoning_effort(body))

        url, headers, payload = self._prepare_upstream_request(request, chat_body)
        model = chat_body.get("model", self.config.default_model)
        request[REQ_MODEL] = model
        request[REQ_CLIENT_PROTOCOL] = "openai_completion"
        request[REQ_PROVIDER_PROTOCOL] = "openai_chat"
        request[REQ_STREAM_STATE] = "streaming" if body.get("stream", False) else "buffering"
        client_wants_stream = bool(body.get("stream", False))

        logger.info("Forwarding completions request to %s", url)

        try:
            async with session.post(url, json=payload, headers=headers) as upstream_resp:
                if upstream_resp.status != 200:
                    error_body = await upstream_resp.text()
                    logger.error("Upstream error: %s - %s", upstream_resp.status, error_body)
                    return self._error_response(
                        f"Upstream error: {upstream_resp.status}: {error_body}",
                        upstream_resp.status,
                    )

                parser = OpenAIStreamParser()
                parsed_chunks = parser.parse_stream(upstream_resp)

                if not client_wants_stream:
                    content, finish_reason, usage = await self._collect_chunks(parsed_chunks)
                    request[REQ_TOKEN_USAGE] = usage
                    warning_text = self._token_warning_text(usage)
                    if warning_text:
                        content = content + warning_text
                    return web.json_response(
                        self._build_completion_json(
                            model=model,
                            content=content,
                            finish_reason=finish_reason or "stop",
                            usage=usage,
                        )
                    )

                response = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": "text/event-stream",
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                    },
                )
                await response.prepare(request)

                completion_id = f"cmpl-{uuid.uuid4().hex[:12]}"
                created = int(time.time())
                usage = TokenUsage()
                async for chunk in parsed_chunks:
                    if chunk.content_type == ContentType.DONE:
                        if chunk.usage:
                            usage = TokenUsage.from_usage_dict(chunk.usage)
                        break
                    if chunk.content_type == ContentType.REASONING:
                        continue
                    if chunk.usage:
                        usage = TokenUsage.from_usage_dict(chunk.usage)
                    if chunk.content or chunk.finish_reason:
                        sse_line = self._format_completion_chunk(
                            completion_id=completion_id,
                            model=model,
                            created=created,
                            text=chunk.content,
                            finish_reason=chunk.finish_reason,
                        )
                        await response.write(sse_line.encode("utf-8"))
                request[REQ_TOKEN_USAGE] = usage
                warning_text = self._token_warning_text(usage)
                if warning_text:
                    sse_line = self._format_completion_chunk(
                        completion_id=completion_id,
                        model=model,
                        created=created,
                        text=warning_text,
                    )
                    await response.write(sse_line.encode("utf-8"))

                await response.write(b"data: [DONE]\n\n")

                await response.write_eof()
                return response

        except Exception as e:
            logger.exception("Error handling completions request")
            return self._error_response(f"Internal error: {str(e)}", 500)

    async def handle_responses(
        self, request: web.Request, session: "aiohttp.ClientSession | None"
    ) -> web.StreamResponse:
        """
        Handle /v1/responses endpoint (Responses API).

        Args:
            request: Client request
            session: HTTP session for upstream calls

        Returns:
            Streaming response
        """
        if session is None:
            return self._error_response("Server not initialized", 500)

        body = await self._read_json_body(request)
        if isinstance(body, web.Response):
            return body

        # Convert Responses API format to Chat Completions format
        # Responses API uses 'input' instead of 'messages'
        input_data = body.get("input", [])
        converted_messages = self._responses_input_to_messages(input_data)
        if not converted_messages:
            return self._error_response("Empty input", 400)

        # Override the client model with the provider-configured model so that
        # -p <platform> selections take effect regardless of the client profile.
        chat_body = {
            "model": self.config.default_model,
            "messages": converted_messages,  # Use converted messages
            "max_tokens": body.get("max_tokens"),
            "temperature": body.get("temperature"),
            "stream": True,  # Always stream for proper parsing
        }
        tools = self._responses_tools_to_chat_tools(body.get("tools"))
        if tools:
            chat_body["tools"] = tools
        tool_choice = self._responses_tool_choice_to_chat_tool_choice(body.get("tool_choice"))
        if tool_choice is not None:
            chat_body["tool_choice"] = tool_choice
        self._apply_reasoning_to_chat_body(chat_body, self._extract_reasoning_effort(body))

        url, headers, payload = self._prepare_upstream_request(request, chat_body)
        model = chat_body.get("model", self.config.default_model)
        request[REQ_MODEL] = model
        request[REQ_CLIENT_PROTOCOL] = "codex_responses"
        request[REQ_PROVIDER_PROTOCOL] = "openai_chat"
        request[REQ_STREAM_STATE] = "streaming" if body.get("stream", False) else "buffering"
        client_wants_stream = bool(body.get("stream", False))

        logger.info("Forwarding responses request to %s", url)

        try:
            async with session.post(url, json=payload, headers=headers) as upstream_resp:
                if upstream_resp.status != 200:
                    error_body = await upstream_resp.text()
                    logger.error("Upstream error: %s - %s", upstream_resp.status, error_body)
                    return self._error_response(
                        f"Upstream error: {upstream_resp.status}: {error_body}",
                        upstream_resp.status,
                    )

                parser = OpenAIStreamParser()
                parsed_chunks = parser.parse_stream(upstream_resp)

                if not client_wants_stream:
                    content, _finish_reason, usage = await self._collect_chunks(parsed_chunks)
                    request[REQ_TOKEN_USAGE] = usage
                    warning_text = self._token_warning_text(usage)
                    if warning_text:
                        content = content + warning_text
                    return web.json_response(
                        self._build_responses_json(model=model, content=content, usage=usage)
                    )

                response = web.StreamResponse(
                    status=200,
                    headers={
                        "Content-Type": "text/event-stream",
                        "Cache-Control": "no-cache",
                        "Connection": "keep-alive",
                    },
                )
                await response.prepare(request)

                transformer = ResponsesTransformer(
                    model=model,
                    max_input_tokens=self.config.max_input_tokens,
                    warning_ratio=self.config.token_warning_ratio,
                )
                async for sse_event in transformer.transform(parsed_chunks):
                    await response.write(sse_event.encode("utf-8"))
                request[REQ_TOKEN_USAGE] = transformer.usage

                await response.write_eof()
                return response

        except Exception as e:
            logger.exception("Error handling responses request")
            return self._error_response(f"Internal error: {str(e)}", 500)
