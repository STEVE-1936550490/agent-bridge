"""Structured request logging primitives."""

from __future__ import annotations

import time
import uuid
from collections import deque
from dataclasses import asdict, dataclass, field
from typing import Any, Literal

from aiohttp import web

TokenUsageSource = Literal["upstream", "estimated", "unavailable"]
TokenWarningLevel = Literal["ok", "approaching", "exceeded", "disabled"]


def _aiohttp_key(
    kind: str,
    name: str,
    value_type: type,
) -> Any:
    """Return typed aiohttp keys when available, otherwise plain string keys."""
    key_factory = getattr(web, kind, None)
    if key_factory is None:
        return name
    return key_factory(name, value_type)


APP_CONFIG = _aiohttp_key("AppKey", "config", object)
APP_REQUEST_LOGS = _aiohttp_key("AppKey", "request_logs", object)
REQ_CLIENT_PROTOCOL = _aiohttp_key("RequestKey", "client_protocol", str)
REQ_MODEL = _aiohttp_key("RequestKey", "model", str)
REQ_PROVIDER_PROTOCOL = _aiohttp_key("RequestKey", "provider_protocol", str)
REQ_REQUEST_ID = _aiohttp_key("RequestKey", "request_id", str)
REQ_STREAM_STATE = _aiohttp_key("RequestKey", "stream_state", str)
REQ_TOKEN_USAGE = _aiohttp_key("RequestKey", "token_usage", object)


def format_timestamp_cst(ts: float) -> str:
    """Format a unix timestamp as UTC+8 time: ``2026-07-06 15:00:23``."""
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime(ts + 8 * 3600))


def evaluate_token_warning(
    input_tokens: int | None,
    max_input_tokens: int,
    warning_ratio: float,
) -> TokenWarningLevel:
    """Return a token-usage warning level for the given input tokens.

    - ``disabled``: max_input_tokens not configured (0).
    - ``exceeded``: input_tokens >= max_input_tokens.
    - ``approaching``: input_tokens >= warning_ratio * max_input_tokens.
    - ``ok``: otherwise.
    """
    if max_input_tokens <= 0:
        return "disabled"
    if input_tokens is None:
        return "disabled"
    if input_tokens >= max_input_tokens:
        return "exceeded"
    if input_tokens >= warning_ratio * max_input_tokens:
        return "approaching"
    return "ok"


def build_token_warning_text(
    warning: TokenWarningLevel,
    input_tokens: int | None,
    max_input_tokens: int,
) -> str | None:
    """Build a human-readable warning string to inject into the response.

    Returns ``None`` when no warning is needed (``ok`` or ``disabled``).
    The returned text is meant to be appended to the response content so
    the Codex terminal displays it inline.
    """
    if warning in {"ok", "disabled"}:
        return None
    shown = input_tokens if input_tokens is not None else "?"
    if warning == "exceeded":
        return (
            "\n\n---\n"
            "⚠️ AgentBridge 提醒：输入 token 已达 "
            f"{shown}（上限 {max_input_tokens}），已超出模型输入限制，"
            "请清理对话历史或缩短上下文。"
        )
    # approaching
    pct = round(input_tokens / max_input_tokens * 100) if input_tokens else 0
    return (
        "\n\n---\n"
        "⚠️ AgentBridge 提醒：输入 token 已达 "
        f"{shown}（上限 {max_input_tokens} 的 {pct}%），接近模型输入限制，"
        "请注意控制上下文长度。"
    )


@dataclass(frozen=True)
class TokenUsage:
    """Token usage attached to a request log."""

    source: TokenUsageSource = "unavailable"
    input_tokens: int | None = None
    output_tokens: int | None = None
    total_tokens: int | None = None

    @staticmethod
    def from_usage_dict(usage: object) -> "TokenUsage":
        """Build a TokenUsage from an upstream usage payload.

        Tolerates several field naming conventions used by OpenAI-compatible
        providers (``prompt_tokens``/``completion_tokens``) and Anthropic-style
        providers (``input_tokens``/``output_tokens``). Missing or non-integer
        fields yield ``None`` rather than raising, so providers that do not
        report usage stay ``unavailable`` instead of breaking the request.
        """
        if not isinstance(usage, dict):
            return TokenUsage()

        def _to_int(value: object) -> int | None:
            if isinstance(value, bool):
                return None
            if isinstance(value, int):
                return value
            if isinstance(value, float) and value.is_integer():
                return int(value)
            if isinstance(value, str) and value.strip().lstrip("-").isdigit():
                return int(value)
            return None

        input_tokens = _to_int(
            usage.get("input_tokens")
            if usage.get("input_tokens") is not None
            else usage.get("prompt_tokens")
        )
        output_tokens = _to_int(
            usage.get("output_tokens")
            if usage.get("output_tokens") is not None
            else usage.get("completion_tokens")
        )
        total_tokens = _to_int(usage.get("total_tokens"))

        if input_tokens is None and output_tokens is None and total_tokens is None:
            return TokenUsage()

        return TokenUsage(
            source="upstream",
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            total_tokens=total_tokens,
        )


@dataclass(frozen=True)
class RequestLog:
    """One structured request log event."""

    request_id: str
    timestamp: float
    method: str
    path: str
    status: int
    latency_ms: float
    provider: str | None
    model: str
    endpoint: str
    client_protocol: str | None
    provider_protocol: str | None
    stream_state: str
    error: str | None = None
    token_usage: TokenUsage = field(default_factory=TokenUsage)
    token_warning: TokenWarningLevel = "disabled"

    def to_dict(self) -> dict:
        data = asdict(self)
        # UTC+8 (Asia/Shanghai) formatted timestamp: 2026-07-06 15:00:23
        data["timestamp_iso"] = format_timestamp_cst(self.timestamp)
        # Human-readable latency in seconds with 2 decimal places
        data["latency_s"] = round(self.latency_ms / 1000.0, 2)
        return data


class RequestLogStore:
    """In-memory bounded request log store."""

    def __init__(self, max_entries: int = 500) -> None:
        self._entries: deque[RequestLog] = deque(maxlen=max_entries)

    def append(self, log: RequestLog) -> None:
        self._entries.append(log)

    def list(self, limit: int | None = None) -> list[dict]:
        entries = list(self._entries)
        if limit is not None:
            entries = entries[-limit:]
        return [entry.to_dict() for entry in entries]


def new_request_id() -> str:
    return f"req_{uuid.uuid4().hex[:16]}"
