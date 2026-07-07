"""OpenAI-compatible streaming response parser.

This parser handles the standard OpenAI Chat Completions SSE
format (``choices``/``delta``/``usage``), including the
``reasoning_content`` separation used by GLM-5.x, DeepSeek-R and
similar providers.
"""

import json
import logging
from dataclasses import dataclass
from enum import Enum
from typing import AsyncIterator

logger = logging.getLogger(__name__)


class ContentType(Enum):
    """Type of content in GLM stream."""

    REASONING = "reasoning"
    CONTENT = "content"
    TOOL_CALL = "tool_call"
    DONE = "done"


@dataclass
class StreamChunk:
    """Parsed chunk from GLM streaming response."""

    content_type: ContentType
    content: str
    raw_chunk: str
    finish_reason: str | None = None
    tool_calls: list[dict] | None = None
    usage: dict | None = None


class OpenAIStreamParser:
    """
    Parser for OpenAI-compatible streaming responses.

    Handles the standard OpenAI Chat Completions SSE format
    (``choices``/``delta``/``usage``) used by GLM-5.x, DeepSeek-R,
    Qwen and other OpenAI-compatible providers.

    Reasoning separation:
    Providers such as GLM-5.x and DeepSeek-R expose chain-of-thought via a
    ``reasoning_content`` (or ``reasoning``) field in the delta, distinct from
    the final ``content``.  This parser classifies such chunks as
    ``ContentType.REASONING`` so transformers can forward or suppress them.

    Token usage handling:
    When the upstream is asked for usage via ``stream_options.include_usage``
    (an OpenAI-standard field), the provider sends a final streaming chunk
    whose ``choices`` is empty and whose top-level ``usage`` carries the token
    counts. Some providers instead attach ``usage`` to the last content chunk.
    Both shapes are supported here: the usage dict is forwarded on the parsed
    chunk regardless of where it appears, and an empty-choices usage chunk is
    emitted as an empty content chunk so the stream is not terminated early.
    """

    def __init__(self) -> None:
        self.in_reasoning = True
        self.buffer = ""

    def parse_sse_line(self, line: str) -> StreamChunk | None:
        """
        Parse a single SSE line from an OpenAI-compatible streaming response.

        Args:
            line: Raw SSE line (e.g., "data: {...}")

        Returns:
            Parsed chunk or None if line should be skipped
        """
        if not line or line.startswith(":"):
            # Skip empty lines and comments
            return None

        if line == "data: [DONE]":
            return StreamChunk(
                content_type=ContentType.DONE,
                content="",
                raw_chunk=line,
                finish_reason="stop",
            )

        if not line.startswith("data: "):
            return None

        # Extract JSON payload
        json_str = line[6:]  # Remove "data: " prefix

        try:
            data = json.loads(json_str)
        except json.JSONDecodeError:
            logger.warning(f"Failed to parse JSON: {json_str}")
            return None

        return self._parse_openai_chunk(data, line)

    def _parse_openai_chunk(self, data: dict, raw_line: str) -> StreamChunk | None:
        """
        Parse a single OpenAI-format streaming chunk.

        Reasoning content may appear in a ``reasoning_content`` (or
        ``reasoning``) field on the delta; tool calls appear in
        ``tool_calls``.  Both are classified and forwarded alongside regular
        content and token usage.
        """
        usage = data.get("usage")
        usage_dict = usage if isinstance(usage, dict) else None

        choices = data.get("choices", [])
        if not choices:
            # OpenAI-compatible providers send a final usage-only chunk with
            # empty choices when stream_options.include_usage is requested.
            # Forward the usage instead of dropping it; keep it as an empty
            # content chunk so the real [DONE] marker still terminates stream.
            if usage_dict:
                return StreamChunk(
                    content_type=ContentType.CONTENT,
                    content="",
                    raw_chunk=raw_line,
                    usage=usage_dict,
                )
            return None

        delta = choices[0].get("delta", {})
        finish_reason = choices[0].get("finish_reason")

        # Check for reasoning content (GLM-5.x / DeepSeek-R use reasoning_content)
        reasoning_content = delta.get("reasoning_content") or delta.get("reasoning")

        if reasoning_content:
            return StreamChunk(
                content_type=ContentType.REASONING,
                content=reasoning_content,
                raw_chunk=raw_line,
                finish_reason=finish_reason,
                usage=usage_dict,
            )

        tool_calls = delta.get("tool_calls")
        if tool_calls:
            return StreamChunk(
                content_type=ContentType.TOOL_CALL,
                content="",
                raw_chunk=raw_line,
                finish_reason=finish_reason,
                tool_calls=tool_calls,
                usage=usage_dict,
            )

        # Regular content
        content = delta.get("content", "")
        if not content and not finish_reason and not usage_dict:
            return None

        # Detect if we're still in reasoning phase based on content markers
        if self.in_reasoning and content:
            # Heuristic: detect reasoning-phase markers in content text.
            # Most providers signal reasoning via the reasoning_content field
            # above; this is a fallback for providers that embed markers.
            if self._is_reasoning_marker(content):
                return StreamChunk(
                    content_type=ContentType.REASONING,
                    content=content,
                    raw_chunk=raw_line,
                    usage=usage_dict,
                )
            else:
                self.in_reasoning = False

        return StreamChunk(
            content_type=ContentType.CONTENT,
            content=content,
            raw_chunk=raw_line,
            finish_reason=finish_reason,
            usage=usage_dict,
        )

    def _is_reasoning_marker(self, content: str) -> bool:
        """
        Check if content text contains a reasoning-phase marker.

        This is a fallback heuristic for providers that embed reasoning
        markers in the content stream rather than using a dedicated
        ``reasoning_content`` field.
        """
        reasoning_markers = ["<reasoning>", "Reasoning:", "Thinking..."]
        return any(marker in content for marker in reasoning_markers)

    async def parse_stream(self, response: "aiohttp.ClientResponse") -> AsyncIterator[StreamChunk]:
        """
        Parse an OpenAI-compatible streaming response into chunks.

        Args:
            response: aiohttp streaming response

        Yields:
            Parsed chunks with content type classification
        """
        async for line in response.content:
            line_text = line.decode("utf-8").strip()
            if not line_text:
                continue

            chunk = self.parse_sse_line(line_text)
            if chunk:
                yield chunk


# Backward-compatible aliases (legacy GLM-specific names).
# The parser is generic OpenAI-compatible; prefer ``OpenAIStreamParser``
# and ``StreamChunk`` in new code.
GLMParser = OpenAIStreamParser
GLMStreamChunk = StreamChunk
