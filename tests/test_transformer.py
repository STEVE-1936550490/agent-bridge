"""Test Codex transformer."""

import pytest

from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
from agent_bridge.transformers.codex import CodexTransformer
from agent_bridge.transformers.responses import ResponsesTransformer


def test_format_chunk():
    """Test basic chunk formatting."""
    transformer = CodexTransformer(model="glm-5.1")
    result = transformer.format_chunk("Hello")
    assert "data:" in result
    assert "glm-5.1" in result
    assert "Hello" in result


def test_format_chunk_with_finish():
    """Test chunk formatting with finish reason."""
    transformer = CodexTransformer()
    result = transformer.format_chunk("Done", finish_reason="stop")
    assert "finish_reason" in result
    assert "stop" in result


def test_format_done():
    """Test [DONE] marker formatting."""
    transformer = CodexTransformer()
    result = transformer.format_done()
    assert result == "data: [DONE]\n\n"


@pytest.mark.asyncio
async def test_transform_stream():
    """Test stream transformation."""
    transformer = CodexTransformer()

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(ContentType.REASONING, "Thinking", "raw2")
        yield GLMStreamChunk(ContentType.CONTENT, " World", "raw3")
        yield GLMStreamChunk(ContentType.DONE, "", "raw4", finish_reason="stop")

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    # Should have content chunks + done marker
    assert len(chunks) >= 2
    assert "data: [DONE]" in chunks[-1]


@pytest.mark.asyncio
async def test_transform_skip_reasoning():
    """Test that reasoning is skipped by default."""
    transformer = CodexTransformer()

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.REASONING, "Thinking...", "raw1")
        yield GLMStreamChunk(ContentType.CONTENT, "Answer", "raw2")
        yield GLMStreamChunk(ContentType.DONE, "", "raw3")

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    # Reasoning should be skipped
    assert "Thinking" not in "".join(chunks)
    assert "Answer" in "".join(chunks)


@pytest.mark.asyncio
async def test_transform_include_reasoning():
    """Test that reasoning can be included."""
    transformer = CodexTransformer()

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.REASONING, "Thinking...", "raw1")
        yield GLMStreamChunk(ContentType.CONTENT, "Answer", "raw2")
        yield GLMStreamChunk(ContentType.DONE, "", "raw3")

    chunks = []
    async for sse_line in transformer.transform(mock_chunks(), include_reasoning=True):
        chunks.append(sse_line)

    # Reasoning should be included
    assert "Thinking" in "".join(chunks)
    assert "Answer" in "".join(chunks)


@pytest.mark.asyncio
async def test_responses_transform_tool_call_stream():
    """Test Responses transformer emits function call events."""
    transformer = ResponsesTransformer()

    async def mock_chunks():
        yield GLMStreamChunk(
            ContentType.TOOL_CALL,
            "",
            "raw1",
            tool_calls=[
                {
                    "index": 0,
                    "id": "call_123",
                    "type": "function",
                    "function": {"name": "shell", "arguments": '{"cmd"'},
                }
            ],
        )
        yield GLMStreamChunk(
            ContentType.TOOL_CALL,
            "",
            "raw2",
            tool_calls=[
                {
                    "index": 0,
                    "function": {"arguments": ': "pwd"}'},
                }
            ],
        )
        yield GLMStreamChunk(ContentType.DONE, "", "raw3", finish_reason="tool_calls")

    events = []
    async for sse_event in transformer.transform(mock_chunks()):
        events.append(sse_event)

    text = "".join(events)
    assert "response.output_item.added" in text
    assert "response.function_call_arguments.delta" in text
    assert "response.function_call_arguments.done" in text
    assert '"type": "function_call"' in text
    assert '"call_id": "call_123"' in text
    assert '{\\"cmd\\": \\"pwd\\"}' in text




@pytest.mark.asyncio
async def test_codex_transformer_injects_token_warning_exceeded() -> None:
    """CodexTransformer should inject warning text when tokens exceed max."""
    from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
    from agent_bridge.transformers.codex import CodexTransformer

    transformer = CodexTransformer(
        model="test-model",
        max_input_tokens=100,
        warning_ratio=0.8,
    )

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(
            ContentType.DONE,
            "",
            "raw2",
            finish_reason="stop",
            usage={"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160},
        )

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    import json as _json
    combined = "".join(chunks)
    # Decode JSON content to check for Chinese text
    all_text = ""
    for line in combined.split("\n"):
        if line.startswith("data: ") and "[DONE]" not in line:
            try:
                data = _json.loads(line[6:])
                delta = data.get("choices", [{}])[0].get("delta", {})
                if "content" in delta:
                    all_text += delta["content"]
            except _json.JSONDecodeError:
                pass
    assert "AgentBridge 提醒" in all_text
    assert "已超出" in all_text
    assert "150" in all_text
    assert "100" in all_text
    assert "data: [DONE]" in combined


@pytest.mark.asyncio
async def test_codex_transformer_injects_token_warning_approaching() -> None:
    """CodexTransformer should inject warning text when tokens approach max."""
    from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
    from agent_bridge.transformers.codex import CodexTransformer

    transformer = CodexTransformer(
        model="test-model",
        max_input_tokens=100,
        warning_ratio=0.8,
    )

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(
            ContentType.DONE,
            "",
            "raw2",
            finish_reason="stop",
            usage={"prompt_tokens": 85, "completion_tokens": 5, "total_tokens": 90},
        )

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    import json as _json
    combined = "".join(chunks)
    all_text = ""
    for line in combined.split("\n"):
        if line.startswith("data: ") and "[DONE]" not in line:
            try:
                data = _json.loads(line[6:])
                delta = data.get("choices", [{}])[0].get("delta", {})
                if "content" in delta:
                    all_text += delta["content"]
            except _json.JSONDecodeError:
                pass
    assert "AgentBridge 提醒" in all_text
    assert "85%" in all_text
    assert "接近" in all_text


@pytest.mark.asyncio
async def test_codex_transformer_no_warning_when_ok() -> None:
    """CodexTransformer should not inject warning when tokens are well below max."""
    from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
    from agent_bridge.transformers.codex import CodexTransformer

    transformer = CodexTransformer(
        model="test-model",
        max_input_tokens=100,
        warning_ratio=0.8,
    )

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(
            ContentType.DONE,
            "",
            "raw2",
            finish_reason="stop",
            usage={"prompt_tokens": 30, "completion_tokens": 5, "total_tokens": 35},
        )

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    combined = "".join(chunks)
    assert "AgentBridge 提醒" not in combined


@pytest.mark.asyncio
async def test_codex_transformer_no_warning_when_disabled() -> None:
    """CodexTransformer should not inject warning when max_input_tokens is 0."""
    from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
    from agent_bridge.transformers.codex import CodexTransformer

    transformer = CodexTransformer(
        model="test-model",
        max_input_tokens=0,
        warning_ratio=0.8,
    )

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(
            ContentType.DONE,
            "",
            "raw2",
            finish_reason="stop",
            usage={"prompt_tokens": 99999, "completion_tokens": 5, "total_tokens": 100004},
        )

    chunks = []
    async for sse_line in transformer.transform(mock_chunks()):
        chunks.append(sse_line)

    combined = "".join(chunks)
    assert "AgentBridge 提醒" not in combined


@pytest.mark.asyncio
async def test_responses_transformer_injects_token_warning() -> None:
    """ResponsesTransformer should inject warning text when tokens exceed max."""
    from agent_bridge.parsers.glm import ContentType, GLMStreamChunk
    from agent_bridge.transformers.responses import ResponsesTransformer

    transformer = ResponsesTransformer(
        model="test-model",
        max_input_tokens=100,
        warning_ratio=0.8,
    )

    async def mock_chunks():
        yield GLMStreamChunk(ContentType.CONTENT, "Hello", "raw1")
        yield GLMStreamChunk(
            ContentType.DONE,
            "",
            "raw2",
            finish_reason="stop",
            usage={"prompt_tokens": 150, "completion_tokens": 10, "total_tokens": 160},
        )

    events = []
    async for sse_event in transformer.transform(mock_chunks()):
        events.append(sse_event)

    import json as _json
    text = "".join(events)
    # Decode delta text from SSE events
    all_text = ""
    for line in text.split("\n"):
        if line.startswith("data: "):
            try:
                data = _json.loads(line[6:])
                if data.get("type") == "response.output_text.delta":
                    all_text += data.get("delta", "")
            except _json.JSONDecodeError:
                pass
    assert "AgentBridge 提醒" in all_text
    assert "已超出" in all_text
    assert "response.completed" in text
