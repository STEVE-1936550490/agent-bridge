"""Serialize interleaved OpenAI tool deltas into contiguous Anthropic blocks."""

from __future__ import annotations

from collections.abc import AsyncIterable, AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from ..observability import TokenUsage
from .anthropic import (
    invalid_response,
    load_json,
    message_id,
    stop_reason,
    tool_input,
    usage_fields,
)
from .gateway_responses import response_chunks


def event(kind: str, **fields: Any) -> dict[str, Any]:
    return {"type": kind, **fields}


async def _chunks(lines: AsyncIterable[bytes]) -> AsyncIterator[dict[str, Any]]:
    # aiohttp iterates by line, regardless of HTTP chunk and UTF-8 boundaries.
    data = []
    async for raw in lines:
        line = raw.rstrip(b"\r\n")
        if line.startswith(b"data:"):
            data.append(line[5:].lstrip(b" "))
        elif not line and data:
            payload = b"\n".join(data)
            data.clear()
            if payload.strip() == b"[DONE]":
                return
            chunk = load_json(payload)
            if not isinstance(chunk, dict) or "error" in chunk:
                raise invalid_response()
            yield chunk
    # An interrupted socket must not turn into a successful message_stop.
    raise invalid_response()


@dataclass
class Tool:
    id: str = ""
    name: str = ""
    fragments: list[str] = field(default_factory=list)
    sent: int = 0
    started: bool = False

    def update(self, delta: dict[str, Any]) -> None:
        fn = delta.get("function", {})
        for key, value in (("id", delta.get("id")), ("name", fn.get("name"))):
            if value is not None:
                if not isinstance(value, str) or getattr(self, key) not in ("", value):
                    raise invalid_response()
                setattr(self, key, value)
        fragment = fn.get("arguments")
        if fragment is not None:
            if not isinstance(fragment, str):
                raise invalid_response()
            if fragment:
                self.fragments.append(fragment)

    def emit(self, index: int, *, finish: bool = False) -> list[dict[str, Any]]:
        if not self.id or not self.name:
            if finish:
                raise invalid_response()
            return []
        result = []
        if not self.started:
            result.append(
                event(
                    "content_block_start",
                    index=index,
                    content_block=event("tool_use", id=self.id, name=self.name, input={}),
                )
            )
            self.started = True
        for fragment in self.fragments[self.sent :]:
            result.append(
                event(
                    "content_block_delta",
                    index=index,
                    delta=event("input_json_delta", partial_json=fragment),
                )
            )
        self.sent = len(self.fragments)
        if finish:
            tool_input("".join(self.fragments))
            result.append(event("content_block_stop", index=index))
        return result


class AnthropicStream:
    def __init__(self, alias: str) -> None:
        self.alias = alias
        self.usage = TokenUsage()
        self.index = 0
        self.text_open = False
        self.tools: dict[int, Tool] = {}
        self.trailing_text: list[str] = []
        self.reason: str | None = None
        self.refused = False

    def _text(self, text: str) -> list[dict[str, Any]]:
        result = []
        if not self.text_open:
            result.append(
                event("content_block_start", index=self.index, content_block=event("text", text=""))
            )
            self.text_open = True
        result.append(
            event("content_block_delta", index=self.index, delta=event("text_delta", text=text))
        )
        return result

    def _close_text(self) -> list[dict[str, Any]]:
        if not self.text_open:
            return []
        self.text_open = False
        self.index += 1
        return [event("content_block_stop", index=self.index - 1)]

    def _accept(self, chunk: dict[str, Any]) -> list[dict[str, Any]]:
        if chunk.get("usage"):
            self.usage = TokenUsage.from_usage_dict(chunk["usage"])
        if chunk.get("choices") == []:
            return []
        choice = chunk["choices"][0]
        if self.reason is not None:
            raise invalid_response()
        self.reason = choice.get("finish_reason")
        delta = choice.get("delta") or {}
        self.refused |= bool(delta.get("refusal"))
        text = delta.get("content") or delta.get("refusal")
        result = []
        if text:
            if not isinstance(text, str):
                raise invalid_response()
            if self.tools:
                self.trailing_text.append(text)
            else:
                result.extend(self._text(text))
        for call in delta.get("tool_calls") or []:
            result.extend(self._close_text())
            key = call["index"]
            if type(key) is not int or key < 0:
                raise invalid_response()
            if key not in self.tools:
                self.tools[key] = Tool()
            tool = self.tools[key]
            tool.update(call)
            # There is no per-call end marker. Only the first tool may stream
            # immediately; later parallel calls wait until this block closes.
            if key == next(iter(self.tools)) and self.reason not in ("length", "content_filter"):
                result.extend(tool.emit(self.index))
        return result

    async def events(
        self, lines: AsyncIterable[bytes], *, responses: bool = False
    ) -> AsyncIterator[dict[str, Any]]:
        yield event(
            "message_start",
            message={
                "id": message_id(),
                "type": "message",
                "role": "assistant",
                "model": self.alias,
                "content": [],
                "stop_reason": None,
                "stop_sequence": None,
                "usage": usage_fields(self.usage),
            },
        )
        chunks = _chunks(lines)
        async for chunk in (response_chunks(chunks) if responses else chunks):
            for item in self._accept(chunk):
                yield item

        if not self.reason:
            raise invalid_response()
        reason = stop_reason(self.reason, refused=self.refused)
        if reason in ("max_tokens", "refusal"):
            # Close an already emitted block but do not start additional tools.
            if any(tool.started for tool in self.tools.values()):
                yield event("content_block_stop", index=self.index)
                self.index += 1
            self.tools.clear()
        if (reason == "tool_use") != bool(self.tools):
            raise invalid_response()
        for tool in self.tools.values():
            for item in tool.emit(self.index, finish=True):
                yield item
            self.index += 1
        for text in self.trailing_text:
            for item in self._text(text):
                yield item
        for item in self._close_text():
            yield item
        yield event(
            "message_delta",
            delta={"stop_reason": reason, "stop_sequence": None},
            usage=usage_fields(self.usage),
        )
        yield event("message_stop")
