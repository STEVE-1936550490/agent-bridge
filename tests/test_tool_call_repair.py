"""Tests for tool_call / tool-response pairing repair.

Codex sometimes sends a conversation history where an assistant ``tool_calls``
message is not followed by the matching ``tool`` response (e.g. after history
truncation or an interrupted turn).  Most upstream providers (MOMA, Kimi, Qwen)
strictly require every ``tool_call_id`` to have a corresponding ``tool``
message and reject the whole request with HTTP 400 otherwise.

``OpenAIHandler._repair_tool_call_messages`` backfills placeholder ``tool``
messages so the request is always structurally valid.
"""

import pytest

from agent_bridge.config import Config, ProviderConfig, UpstreamConfig
from agent_bridge.handlers.openai import OpenAIHandler


def _make_config() -> Config:
    return Config(
        upstream=UpstreamConfig(base_url="https://moma.cmecloud.cn/v1", api_key="test-key"),
        providers={
            "test": ProviderConfig(
                base_url="https://moma.cmecloud.cn/v1",
                api_key="test-key",
                model="kimi/kimi-k3",
                provider_api="openai_chat",
                client_protocol="codex_responses",
                reasoning_mode="auto",
            )
        },
        active_provider="test",
    )


@pytest.fixture()
def handler() -> OpenAIHandler:
    config = _make_config()
    config.apply_provider("test")
    return OpenAIHandler(config)


# ── _repair_tool_call_messages unit tests ────────────────────────────


class TestRepairToolCallMessages:
    """Unit tests for the static _repair_tool_call_messages method."""

    def test_no_messages(self) -> None:
        """None or non-list input is a no-op."""
        OpenAIHandler._repair_tool_call_messages(None)
        OpenAIHandler._repair_tool_call_messages([])

    def test_already_paired_no_change(self) -> None:
        """Messages with all tool_calls answered are left untouched."""
        messages = [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "exec", "arguments": "{}"},
                    }
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "result"},
            {"role": "assistant", "content": "done"},
        ]
        original = [dict(m) for m in messages]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert messages == original

    def test_single_missing_tool_response(self) -> None:
        """A missing tool response is backfilled right after the assistant msg."""
        messages = [
            {"role": "user", "content": "hello"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "exec", "arguments": "{}"},
                    }
                ],
            },
            # NOTE: no tool message for call_1
            {"role": "assistant", "content": "done"},
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        # A placeholder tool message should be inserted at index 2
        assert len(messages) == 4
        assert messages[2] == {
            "role": "tool",
            "tool_call_id": "call_1",
            "content": "[no tool output]",
        }
        # Original assistant message preserved
        assert messages[3]["role"] == "assistant"
        assert messages[3]["content"] == "done"

    def test_multiple_missing_tool_responses(self) -> None:
        """Multiple missing tool responses for one assistant message."""
        messages = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_a",
                        "type": "function",
                        "function": {"name": "f1", "arguments": "{}"},
                    },
                    {
                        "id": "call_b",
                        "type": "function",
                        "function": {"name": "f2", "arguments": "{}"},
                    },
                ],
            },
            # neither call_a nor call_b has a tool response
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert len(messages) == 3
        assert messages[1]["role"] == "tool"
        assert messages[1]["tool_call_id"] == "call_a"
        assert messages[2]["role"] == "tool"
        assert messages[2]["tool_call_id"] == "call_b"

    def test_partial_missing_then_present(self) -> None:
        """One tool_call answered, one missing — only the missing one is backfilled."""
        messages = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "f1", "arguments": "{}"},
                    },
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "f2", "arguments": "{}"},
                    },
                ],
            },
            {"role": "tool", "tool_call_id": "call_1", "content": "result1"},
            # call_2 is missing
            {"role": "assistant", "content": "next"},
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert len(messages) == 4
        # Placeholder for call_2 is inserted right after the assistant message
        assert messages[1] == {
            "role": "tool",
            "tool_call_id": "call_2",
            "content": "[no tool output]",
        }

    def test_multiple_assistant_messages_missing(self) -> None:
        """Multiple assistant messages with missing tool responses."""
        messages = [
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "f1", "arguments": "{}"},
                    }
                ],
            },
            {"role": "user", "content": "again"},
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_2",
                        "type": "function",
                        "function": {"name": "f2", "arguments": "{}"},
                    }
                ],
            },
            # both call_1 and call_2 missing
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert len(messages) == 5
        # After first assistant (index 0) -> placeholder for call_1
        assert messages[1]["role"] == "tool"
        assert messages[1]["tool_call_id"] == "call_1"
        # user message now at index 2
        assert messages[2]["role"] == "user"
        # second assistant now at index 3
        assert messages[3]["role"] == "assistant"
        # placeholder for call_2 at index 4
        assert messages[4]["role"] == "tool"
        assert messages[4]["tool_call_id"] == "call_2"

    def test_no_tool_calls_no_change(self) -> None:
        """Assistant messages without tool_calls are ignored."""
        messages = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi"},
        ]
        original = [dict(m) for m in messages]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert messages == original

    def test_empty_tool_calls_list(self) -> None:
        """An empty tool_calls list is ignored."""
        messages = [
            {"role": "assistant", "content": "hi", "tool_calls": []},
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert len(messages) == 1

    def test_tool_message_without_matching_call(self) -> None:
        """A stray tool message (no matching tool_call) doesn't cause issues."""
        messages = [
            {"role": "tool", "tool_call_id": "orphan", "content": "x"},
            {"role": "user", "content": "hi"},
        ]
        OpenAIHandler._repair_tool_call_messages(messages)
        assert len(messages) == 2  # no insertions


# ── Integration via _prepare_upstream_request ────────────────────────


class TestPrepareUpstreamRequestRepair:
    """Verify _repair_tool_call_messages is invoked in _prepare_upstream_request."""

    def test_prepare_upstream_repairs_messages(self, handler: OpenAIHandler) -> None:
        """The full request-prep path repairs broken tool-call pairing."""
        from aiohttp.web import Request
        from multidict import CIMultiDictProxy

        # Minimal fake request — we only need it to pass through the method.
        class FakeRequest:
            pass

        body = {
            "model": "kimi/kimi-k3",
            "messages": [
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_42",
                            "type": "function",
                            "function": {"name": "exec", "arguments": "{}"},
                        }
                    ],
                },
                # missing tool response for call_42
                {"role": "assistant", "content": "done"},
            ],
            "stream": True,
        }

        url, headers, payload = handler._prepare_upstream_request(FakeRequest(), body)

        msgs = payload["messages"]
        # Should now contain a backfilled tool message
        tool_msgs = [m for m in msgs if m.get("role") == "tool"]
        assert len(tool_msgs) == 1
        assert tool_msgs[0]["tool_call_id"] == "call_42"
        assert tool_msgs[0]["content"] == "[no tool output]"
