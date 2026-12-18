"""End-to-end gateway tests. All networking is on loopback."""

import asyncio
import json
import logging
import secrets
from contextlib import asynccontextmanager

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from agent_bridge.gateway import create_gateway
from agent_bridge.gateway_config import load_gateway_config

MESSAGES = "/v1/messages"
MODEL = "claude-sonnet-4-6"
USAGE = {"prompt_tokens": 17, "completion_tokens": 4, "total_tokens": 21}


def request_body(text="你好", **fields):
    return {
        "model": MODEL,
        "messages": [{"role": "user", "content": text}],
        "max_tokens": 123,
        **fields,
    }


def completion(content="Hello", reason="stop", **extra):
    return web.json_response(
        {
            "id": "chatcmpl-upstream",
            "model": "gpt-4.1",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": reason,
                    "message": {"role": "assistant", "content": content, **extra},
                }
            ],
            "usage": USAGE,
        }
    )


@pytest.fixture
def gateway(tmp_path, monkeypatch):
    local_key, upstream_key = secrets.token_hex(), secrets.token_hex()
    monkeypatch.setenv("AGENT_BRIDGE_GATEWAY_KEY", local_key)
    monkeypatch.setenv("OPENAI_API_KEY", upstream_key)
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "REQUEST_METHOD"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)

    @asynccontextmanager
    async def start(handler=None, **provider):
        calls = []

        async def upstream(request):
            body = await request.json()
            assert request.headers["Authorization"] == f"Bearer {upstream_key}"
            assert "x-api-key" not in request.headers
            assert "anthropic-version" not in request.headers
            assert local_key not in str(request.headers)
            calls.append(body)
            if handler:
                return await handler(request, body)
            return completion()

        app = web.Application(client_max_size=32 * 1024 * 1024)
        app.router.add_post("/v1/chat/completions", upstream)
        app.router.add_post("/v1/responses", upstream)
        async with TestServer(app) as mock:
            config_path = tmp_path / "config.yaml"
            config_path.write_text(
                yaml.safe_dump(
                    {
                        "gateway": {"provider": "test"},
                        "max_input_tokens": 10,
                        "providers": {
                            "test": {
                                "model": "gpt-4.1",
                                "base_url": str(mock.make_url("/v1")),
                                **provider,
                            }
                        },
                    }
                )
            )
            config = load_gateway_config(str(config_path))
            headers = {"x-api-key": local_key, "anthropic-version": "2023-06-01"}
            async with TestClient(TestServer(create_gateway(config)), headers=headers) as client:
                yield client, calls

    return start


async def test_conversion_and_logs_are_independent_of_message_content(gateway, caplog):
    caplog.set_level(logging.INFO)
    private = "private-input-" + secrets.token_hex()
    async with gateway() as (client, calls):
        reply = await client.post(
            MESSAGES,
            json=request_body(private, system="be brief"),
            headers={"X-Request-ID": private},
        )
        assert reply.status == 200
        assert reply.headers["request-id"] != private
        body = await reply.json()
        assert calls == [
            {
                "model": "gpt-4.1",
                "stream": False,
                "max_completion_tokens": 123,
                "messages": [
                    {"role": "system", "content": "be brief"},
                    {"role": "user", "content": private},
                ],
            }
        ]
        assert body["id"].startswith("msg_")
        assert (body["role"], body["type"], body["model"]) == ("assistant", "message", MODEL)
        assert body["content"] == [{"type": "text", "text": "Hello"}]
        assert body["stop_reason"] == "end_turn"
        assert body["usage"] == {"input_tokens": 17, "output_tokens": 4}
        logs = await (await client.get("/logs")).json()
        log = logs["data"][-1]
        assert log["token_usage"]["total_tokens"] == 21
        assert log["token_warning"] == "exceeded"
        assert log["latency_ms"] >= 0
        assert log["model"] == "gpt-4.1"
        assert log["request_id"] == reply.headers["request-id"]
        assert private not in caplog.text + str(logs)


async def test_multiturn_vision_and_system_blocks(gateway):
    image = {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/png", "data": "YQ=="},
    }
    url = {"type": "image", "source": {"type": "url", "url": "https://example.org/img.png"}}
    async with gateway() as (client, calls):
        response = await client.post(
            MESSAGES,
            json=request_body(
                system=[{"type": "text", "text": "first"}, {"type": "text", "text": "second"}],
                messages=[
                    {"role": "user", "content": "question"},
                    {"role": "assistant", "content": "answer"},
                    {"role": "user", "content": [image, {"type": "text", "text": "next"}, url]},
                ],
                top_p=0.7,
                temperature=0.1,
                stop_sequences=["END"],
            ),
        )
        assert response.status == 200
        assert calls[0]["messages"] == [
            {"role": "system", "content": "first\nsecond"},
            {"role": "user", "content": "question"},
            {"role": "assistant", "content": "answer"},
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "data:image/png;base64,YQ=="}},
                    {"type": "text", "text": "next"},
                    {"type": "image_url", "image_url": {"url": "https://example.org/img.png"}},
                ],
            },
        ]
        assert calls[0]["stop"] == ["END"]
        assert calls[0]["top_p"] == 0.7
        assert calls[0]["temperature"] == 0.1


async def test_count_tokens_is_an_explicit_local_estimate(gateway):
    async with gateway() as (client, calls):
        body = request_body()
        del body["max_tokens"]
        reply = await client.post(MESSAGES + "/count_tokens", json=body)
        assert reply.status == 200
        assert reply.headers["X-Token-Count-Source"] == "estimated"
        assert (await reply.json())["input_tokens"] > 0
        assert calls == []


def tool_call(id, args):
    return {"id": id, "type": "function", "function": {"name": "lookup", "arguments": args}}


async def test_parallel_tool_call_round_trip_without_duplicate_results(gateway):
    async def model(request, payload):
        if payload["messages"][-1]["role"] == "user" and len(payload["messages"]) == 1:
            return completion(
                "checking",
                "tool_calls",
                tool_calls=[tool_call("call1", '{"x":1}'), tool_call("call2", '{"x":2}')],
            )
        return completion("done")

    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    body = request_body(
        tools=[{"name": "lookup", "description": "find", "input_schema": schema}],
        tool_choice={"type": "any", "disable_parallel_tool_use": False},
    )
    async with gateway(model) as (client, calls):
        response = await client.post(MESSAGES, json=body)
        assert response.status == 200
        first = await response.json()
        assert calls[0]["tools"] == [
            {
                "type": "function",
                "function": {"name": "lookup", "description": "find", "parameters": schema},
            }
        ]
        assert calls[0]["tool_choice"] == "required"
        assert calls[0]["parallel_tool_calls"] is True
        assert first["stop_reason"] == "tool_use"
        assert first["content"] == [
            {"type": "text", "text": "checking"},
            {"type": "tool_use", "id": "call1", "name": "lookup", "input": {"x": 1}},
            {"type": "tool_use", "id": "call2", "name": "lookup", "input": {"x": 2}},
        ]
        body["messages"].extend(
            [
                {"role": "assistant", "content": first["content"]},
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "call1",
                            "content": [{"type": "text", "text": "abc"}],
                        },
                        {
                            "type": "tool_result",
                            "tool_use_id": "call2",
                            "content": "timeout",
                            "is_error": True,
                        },
                        {"type": "text", "text": "summarize"},
                    ],
                },
            ]
        )
        body["tool_choice"] = {"type": "tool", "name": "lookup", "disable_parallel_tool_use": True}
        second = await client.post(MESSAGES, json=body)
        assert second.status == 200
        messages = calls[1]["messages"]
        assert len(messages) == 5
        assert messages[1]["content"] == "checking"
        assert json.loads(messages[1]["tool_calls"][0]["function"]["arguments"]) == {"x": 1}
        assert messages[2] == {"role": "tool", "tool_call_id": "call1", "content": "abc"}
        assert messages[3]["tool_call_id"] == "call2"
        assert "timeout" in messages[3]["content"] and "error" in messages[3]["content"]
        assert messages[4] == {"role": "user", "content": "summarize"}
        assert calls[1]["tool_choice"] == {"type": "function", "function": {"name": "lookup"}}
        assert calls[1]["parallel_tool_calls"] is False


async def test_tool_result_with_image_is_sent_once(gateway):
    async with gateway() as (client, calls):
        body = request_body(
            messages=[
                {"role": "user", "content": "screenshot"},
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "name": "capture", "id": "c", "input": {}}],
                },
                {
                    "role": "user",
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "c",
                            "content": [
                                {
                                    "type": "image",
                                    "source": {
                                        "type": "base64",
                                        "media_type": "image/png",
                                        "data": "YQ==",
                                    },
                                }
                            ],
                        }
                    ],
                },
            ]
        )
        assert (await client.post(MESSAGES, json=body)).status == 200
        messages = calls[0]["messages"]
        assert messages[2]["role"] == "tool"
        assert messages[3]["role"] == "user"
        assert str(messages).count("data:image/png;base64,YQ==") == 1


@pytest.mark.parametrize(
    "body",
    [
        {},
        [],
        request_body(max_tokens=True),
        request_body(messages=[]),
        request_body(stream="yes"),
        request_body(
            messages=[
                {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "orphan"}]}
            ]
        ),
        request_body(
            messages=[
                {
                    "role": "assistant",
                    "content": [{"type": "tool_use", "id": "a", "name": "x", "input": {}}],
                }
            ]
        ),
        request_body(messages=[{"role": "user", "content": [{"type": "document"}]}]),
        request_body(tools=[{"name": "invalid"}]),
        request_body(tool_choice={"type": "tool"}),
        request_body(model="not-configured"),
    ],
)
async def test_reject_bad_input_before_upstream(gateway, body):
    async with gateway() as (client, calls):
        response = await client.post(MESSAGES, json=body)
        assert response.status == (
            404 if isinstance(body, dict) and body.get("model") == "not-configured" else 400
        )
        assert (await response.json())["type"] == "error"
        assert not calls


@pytest.mark.parametrize(
    ("reason", "expected"), [("length", "max_tokens"), ("content_filter", "refusal")]
)
async def test_finish_reason(gateway, reason, expected):
    async def model(request, payload):
        return completion("partial", reason)

    async with gateway(model) as (client, _):
        assert (await (await client.post(MESSAGES, json=request_body())).json())[
            "stop_reason"
        ] == expected


@pytest.mark.parametrize(
    ("status", "expected"), [(400, 400), (401, 502), (403, 502), (429, 429), (500, 502), (503, 503)]
)
async def test_never_relay_upstream_errors_or_credentials(gateway, status, expected, caplog):
    async def fail(request, payload):
        return web.Response(status=status, text=request.headers["Authorization"] + str(payload))

    caplog.set_level(logging.INFO)
    async with gateway(fail) as (client, _):
        response = await client.post(MESSAGES, json=request_body("private-data", stream=True))
        assert response.status == expected
        text = await response.text()
        assert json.loads(text)["type"] == "error"
        logs = await (await client.get("/logs")).text()
        import os

        for value in (
            "private-data",
            os.environ["OPENAI_API_KEY"],
            os.environ["AGENT_BRIDGE_GATEWAY_KEY"],
        ):
            assert value not in text + logs + caplog.text


async def test_requests_actually_overlap_and_stay_separate(gateway):
    size = 10
    ready = asyncio.Event()
    count = 0

    async def model(request, payload):
        nonlocal count
        count += 1
        if count == size:
            ready.set()
        await asyncio.wait_for(ready.wait(), timeout=3)
        return completion(payload["messages"][-1]["content"])

    async with gateway(model) as (client, _):
        replies = await asyncio.gather(
            *(client.post(MESSAGES, json=request_body(str(i))) for i in range(size))
        )
        data = [await r.json() for r in replies]
        assert [x["content"][0]["text"] for x in data] == [str(i) for i in range(size)]
        assert len({x["id"] for x in data}) == size


@pytest.mark.parametrize("source", ["explicit", "HTTP_PROXY", "http_proxy"])
async def test_outbound_proxy_receives_actual_http_requests(gateway, monkeypatch, source):
    seen = []

    async def proxy(request):
        seen.append(request.raw_path)
        return completion("via proxy")

    app = web.Application()
    app.router.add_post("/v1/chat/completions", proxy)
    async with TestServer(app) as relay:
        endpoint = str(relay.make_url("/"))
        if source == "explicit":
            monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
            monkeypatch.setenv("NO_PROXY", "*")
            settings = {"url": endpoint}
        else:
            monkeypatch.setenv(source, endpoint)
            settings = {}
        async with gateway(proxy=settings) as (client, calls):
            result = await client.post(MESSAGES, json=request_body())
            assert result.status == 200
            assert (await result.json())["content"][0]["text"] == "via proxy"
            assert not calls
            assert seen[0].startswith("http://127.0.0.1:")
            assert seen[0].endswith("/v1/chat/completions")


async def test_https_proxy_connect_never_silently_retries_direct(gateway, monkeypatch):
    lines = []

    async def proxy(reader, writer):
        headers = await reader.readuntil(b"\r\n\r\n")
        lines.append(headers)
        writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\n\r\n")
        await writer.drain()
        writer.close()

    async with await asyncio.start_server(proxy, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
        async with gateway(base_url="https://127.0.0.1:1/v1") as (client, _):
            assert (await client.post(MESSAGES, json=request_body())).status == 502
            assert len(lines) == 1
            assert lines[0].startswith(b"CONNECT 127.0.0.1:1 ")
            assert b"Authorization:" not in lines[0]


@pytest.mark.parametrize("settings", [{"use_env": False}, {}])
async def test_environment_proxy_opt_out(gateway, monkeypatch, settings):
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    if not settings:
        monkeypatch.setenv("no_proxy", "127.0.0.1")
    async with gateway(proxy=settings) as (client, calls):
        assert (await client.post(MESSAGES, json=request_body())).status == 200
        assert len(calls) == 1


def chunk(reason=None, **delta):
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]}


def frame(data):
    return b"data: " + json.dumps(data, ensure_ascii=False).encode() + b"\r\n\r\n"


def upstream_stream(*events, done=True):
    async def mock(request, payload):
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        await reply.write(b": keep-alive\n\n")
        for event in events:
            data = event if isinstance(event, bytes) else frame(event)
            await reply.write(data)
        if done:
            await reply.write(b"data: [DONE]\n\n")
        return reply

    return mock


async def events(response):
    assert response.status == 200
    assert response.content_type == "text/event-stream"
    text = await response.text()
    assert "[DONE]" not in text
    result = []
    for block in text.strip().split("\n\n"):
        name, data = block.splitlines()
        event = json.loads(data.removeprefix("data: "))
        assert name == "event: " + event["type"]
        result.append(event)
    return result


async def test_stream_text_appears_before_upstream_finishes(gateway):
    proceed = asyncio.Event()

    async def model(request, payload):
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        first = frame(chunk(content="你好"))
        split = first.index("你".encode()) + 1
        await reply.write(first[:split])
        await reply.write(first[split:])
        await asyncio.wait_for(proceed.wait(), 3)
        await reply.write(frame(chunk("length", content="!")))
        await reply.write(frame({"choices": [], "usage": USAGE}))
        await reply.write(b"data: [DONE]\n\n")
        return reply

    async with gateway(model) as (client, calls):
        try:
            reply = await asyncio.wait_for(client.post(MESSAGES, json=request_body(stream=True)), 2)
            assert reply.content_type == "text/event-stream"
            assert reply.headers["request-id"]
            assert calls[0]["stream_options"] == {"include_usage": True}
            frames = []
            for expected in ("message_start", "content_block_start", "content_block_delta"):
                data = await asyncio.wait_for(reply.content.readuntil(b"\n\n"), 2)
                assert data.startswith(f"event: {expected}".encode())
                frames.append(json.loads(data.split(b"data: ")[1]))
            assert frames[0]["message"]["model"] == MODEL
            assert frames[2]["delta"] == {"type": "text_delta", "text": "你好"}
        finally:
            proceed.set()
        remaining = await events(reply)
        assert [e["type"] for e in remaining] == [
            "content_block_delta",
            "content_block_stop",
            "message_delta",
            "message_stop",
        ]
        assert remaining[2]["delta"]["stop_reason"] == "max_tokens"
        assert remaining[2]["usage"] == {"input_tokens": 17, "output_tokens": 4}
        logs = await (await client.get("/logs")).json()
        assert logs["data"][-1]["token_usage"]["source"] == "upstream"


async def test_stream_tool_calls_split_across_interleaved_chunks(gateway):
    mock = upstream_stream(
        chunk(
            role="assistant",
            content="first",
            tool_calls=[
                {"index": 0, **tool_call("a", '{"a":')},
                {"index": 1, **tool_call("b", '{"b":')},
            ],
        ),
        chunk(tool_calls=[{"index": 1, "function": {"arguments": "2}"}}]),
        chunk("tool_calls", tool_calls=[{"index": 0, "function": {"arguments": "1}"}}]),
        {"choices": [], "usage": USAGE},
    )
    async with gateway(mock) as (client, _):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert result[0]["type"] == "message_start"
        assert result[-1]["type"] == "message_stop"
        assert result[-2]["delta"] == {"stop_reason": "tool_use", "stop_sequence": None}
        assert result[-2]["usage"]["input_tokens"] == 17
        blocks = []
        current = None
        for event in result[1:-2]:
            if event["type"] == "content_block_start":
                assert current is None and event["index"] == len(blocks)
                current = event["content_block"]
                fragments = []
            elif event["type"] == "content_block_delta":
                assert event["index"] == len(blocks)
                delta = event["delta"]
                if current["type"] == "tool_use":
                    assert delta["type"] == "input_json_delta"
                    fragments.append(delta["partial_json"])
                else:
                    fragments.append(delta["text"])
            else:
                assert event["type"] == "content_block_stop"
                assert event["index"] == len(blocks)
                blocks.append((current.get("id"), "".join(fragments)))
                current = None
        assert blocks == [(None, "first"), ("a", '{"a":1}'), ("b", '{"b":2}')]


@pytest.mark.parametrize(
    "mock",
    [
        upstream_stream(chunk(content="partial"), done=False),
        upstream_stream(chunk(content="partial"), b"data: malformed-SECRET\n\n"),
        upstream_stream({"error": {"message": "SECRET"}}),
        upstream_stream(
            chunk("tool_calls", tool_calls=[{"index": 0, **tool_call("a", "{SECRET")}])
        ),
        upstream_stream(chunk("stop", content="truncated"), done=False),
    ],
)
async def test_broken_stream_is_sanitized_and_never_looks_complete(gateway, mock, caplog):
    async with gateway(mock) as (client, _):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert result[-1]["type"] == "error"
        assert not any(x["type"] == "message_stop" for x in result)
        logs = await (await client.get("/logs")).json()
        assert logs["data"][-1]["stream_state"] == "error"
        assert "SECRET" not in caplog.text + str(result[-1]) + str(logs)


async def test_upstream_refusal_and_unknown_usage(gateway):
    async with gateway(upstream_stream(chunk("stop", refusal="declined"))) as (client, _):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert result[-2]["delta"]["stop_reason"] == "refusal"
        assert result[2]["delta"]["text"] == "declined"
        logs = await (await client.get("/logs")).json()
        assert logs["data"][-1]["token_usage"]["source"] == "unavailable"


async def test_gpt5_uses_developer_and_rejects_unsupported_stop(gateway):
    async with gateway(model="gpt-5") as (client, calls):
        reply = await client.post(
            MESSAGES,
            json=request_body(
                model="gpt-5",
                system="instructions",
                temperature=0.1,
                top_p=0.9,
                metadata={"user_id": "private"},
                thinking={"type": "disabled"},
            ),
        )
        assert reply.status == 200
        assert calls[0]["messages"][0] == {"role": "developer", "content": "instructions"}
        assert not {"temperature", "top_p", "metadata", "thinking"} & calls[0].keys()
        bad = await client.post(MESSAGES, json=request_body(stop_sequences=["END"]))
        assert bad.status == 400
        assert len(calls) == 1


async def test_disconnect_cancels_upstream_and_preserves_next_request(gateway):
    cancelled = asyncio.Event()

    async def model(request, payload):
        if not payload["stream"]:
            return completion()
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        try:
            await reply.write(frame(chunk(content="start")))
            await asyncio.Event().wait()
        finally:
            cancelled.set()

    async with gateway(model) as (client, calls):
        response = await client.post(MESSAGES, json=request_body(stream=True))
        assert await response.content.readline() == b"event: message_start\n"
        response.close()
        await asyncio.wait_for(cancelled.wait(), timeout=3)
        logs = await (await client.get("/logs")).json()
        assert logs["data"][-1]["stream_state"] == "disconnected"
        assert (await client.post(MESSAGES, json=request_body())).status == 200
        assert len(calls) == 2


async def test_proxy_connection_failure_does_not_retry_direct(gateway, unused_tcp_port):
    async with gateway(proxy={"url": f"http://127.0.0.1:{unused_tcp_port}"}) as (client, calls):
        response = await client.post(MESSAGES, json=request_body())
        assert response.status == 502
        assert not calls


async def test_stream_with_tool_truncated_by_token_limit_does_not_run_partial_call(gateway):
    mock = upstream_stream(
        chunk("length", tool_calls=[{"index": 0, **tool_call("call1", '{"a":')}])
    )
    async with gateway(mock) as (client, _):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert result[-1]["type"] == "message_stop"
        assert result[-2]["delta"]["stop_reason"] == "max_tokens"


async def test_nonstream_token_limit_with_incomplete_tool_returns_only_text(gateway):
    async def model(request, payload):
        return completion("partial", "length", tool_calls=[tool_call("cut", '{"x":')])

    async with gateway(model) as (client, _):
        reply = await client.post(MESSAGES, json=request_body())
        assert reply.status == 200
        content = await reply.json()
        assert content["content"] == [{"type": "text", "text": "partial"}]
        assert content["stop_reason"] == "max_tokens"


@pytest.mark.parametrize("arguments", ["not-json", "[1]", "{" + '"x":NaN}'])
async def test_invalid_tool_arguments_are_not_forwarded(gateway, arguments):
    async def model(request, payload):
        return completion(None, "tool_calls", tool_calls=[tool_call("call1", arguments)])

    async with gateway(model) as (client, _):
        reply = await client.post(MESSAGES, json=request_body())
        assert reply.status == 502
        assert arguments not in await reply.text()


async def test_reject_invalid_json_and_wrong_version(gateway):
    async with gateway() as (client, calls):
        for headers, data in [
            ({"Content-Type": "application/json"}, b"{bad"),
            (
                {"Content-Type": "application/json"},
                json.dumps(request_body(top_p=float("nan"))).encode(),
            ),
            (
                {"Content-Type": "application/json", "anthropic-version": "invalid"},
                json.dumps(request_body()).encode(),
            ),
        ]:
            reply = await client.post(MESSAGES, data=data, headers=headers)
            assert reply.status == 400
            assert (await reply.json())["error"]["type"] == "invalid_request_error"
        assert not calls


async def test_unauthorized_request_cannot_trigger_upstream(gateway):
    async with gateway() as (client, calls):
        reply = await client.post(
            MESSAGES, json=request_body(), headers={"Authorization": "Bearer wrong"}
        )
        assert reply.status == 401
        assert not calls


async def test_invalid_or_redirected_upstream_never_forwards_headers(gateway):
    async def redirect(request, payload):
        return web.Response(status=307, headers={"Location": "/v1/chat/completions"})

    async with gateway(redirect) as (client, calls):
        reply = await client.post(MESSAGES, json=request_body())
        assert reply.status == 502
        assert len(calls) == 1


def response_data(*output, status="completed", reason=None):
    return {
        "object": "response",
        "status": status,
        "output": list(output),
        "incomplete_details": {"reason": reason} if reason else None,
        "usage": {"input_tokens": 17, "output_tokens": 4, "total_tokens": 21},
    }


def response_text(text):
    return {
        "type": "message",
        "role": "assistant",
        "content": [{"type": "output_text", "text": text}],
    }


def response_tool(num="1", args='{"x":1}'):
    return {
        "type": "function_call",
        "id": "fc_" + num,
        "call_id": "call_" + num,
        "name": "lookup",
        "arguments": args,
        "status": "completed",
    }


def test_astra_official_auto_route_and_override():
    from agent_bridge.gateway_config import gateway_from_mapping

    creds = {"AGENT_BRIDGE_GATEWAY_KEY": "test-local", "OPENAI_API_KEY": "test-upstream"}
    cfg = gateway_from_mapping({}, credentials=creds)
    assert cfg.api_for("gpt-6.3-astra") == "openai_responses"
    assert cfg.api_for("gpt-6.3-astra-2026-12-11") == "openai_responses"
    assert cfg.api_for("gpt-5.4") == "openai_chat"
    assert cfg.api_for("gpt-60-other") == "openai_chat"
    for opts in ({"base_url": "https://mock.example/v1"}, {"provider_api": "openai_chat"}):
        cfg = gateway_from_mapping(
            {"gateway": {"provider": "a"}, "providers": {"a": opts}}, credentials=creds
        )
        assert cfg.api_for("gpt-6.3-astra") == "openai_chat"
    with pytest.raises(ValueError):
        gateway_from_mapping(
            {"gateway": {"provider": "a"}, "providers": {"a": {"provider_api": "other"}}},
            credentials=creds,
        )


async def test_responses_tools_and_history(gateway):
    async def model(request, payload):
        assert request.path == "/v1/responses"
        if len(calls) == 1:
            return web.json_response(
                response_data(
                    {"type": "reasoning", "summary": []},
                    response_text("checking"),
                    response_tool(),
                    response_tool("2", '{"x":2}'),
                )
            )
        return web.json_response(response_data(response_text("done")))

    schema = {"type": "object", "properties": {"x": {"type": "integer"}}}
    body = request_body(
        system="be brief",
        tools=[{"name": "lookup", "description": "find", "input_schema": schema}],
        tool_choice={"type": "tool", "name": "lookup", "disable_parallel_tool_use": True},
        temperature=0,
        top_p=0.6,
        metadata={"user_id": "never forward"},
    )
    async with gateway(model, provider_api="openai_responses", model="gpt-6.3-astra") as (
        client,
        calls,
    ):
        first = await client.post(MESSAGES, json=body)
        assert first.status == 200
        msg = await first.json()
        assert msg["stop_reason"] == "tool_use" and msg["model"] == MODEL
        assert [b.get("id") for b in msg["content"]] == [None, "call_1", "call_2"]
        assert msg["content"][-1]["input"] == {"x": 2}
        assert msg["usage"] == {"input_tokens": 17, "output_tokens": 4}
        p = calls[0]
        assert p["model"] == "gpt-6.3-astra" and p["store"] is False
        assert p["input"][0] == {"role": "developer", "content": "be brief"}
        assert p["max_output_tokens"] == 123
        assert (
            not {
                "stream_options",
                "messages",
                "temperature",
                "top_p",
                "metadata",
                "max_completion_tokens",
                "previous_response_id",
            }
            & p.keys()
        )
        assert p["tools"] == [
            {
                "type": "function",
                "name": "lookup",
                "parameters": schema,
                "description": "find",
                "strict": False,
            }
        ]
        assert (
            p["tool_choice"] == {"type": "function", "name": "lookup"}
            and not p["parallel_tool_calls"]
        )
        body["messages"] += [
            {"role": "assistant", "content": msg["content"]},
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_1",
                        "content": [{"type": "tool_reference", "tool_name": "Read"}],
                    },
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_2",
                        "content": "missing",
                        "is_error": True,
                    },
                ],
            },
        ]
        reply = await client.post(MESSAGES, json=body)
        assert reply.status == 200
        assert (await reply.json())["content"][0]["text"] == "done"
        history = calls[-1]["input"]
        assert [i.get("type") for i in history[-4:]] == ["function_call"] * 2 + [
            "function_call_output"
        ] * 2
        assert [i["call_id"] for i in history[-4:]] == ["call_1", "call_2"] * 2
        assert "Read" in history[-2]["output"] and "missing" in history[-1]["output"]
        assert json.loads(history[-4]["arguments"]) == {"x": 1}
        log = (await (await client.get("/logs")).json())["data"][-1]
        assert (
            log["provider_protocol"] == "openai_responses"
            and log["token_usage"]["total_tokens"] == 21
        )
        assert "never forward" not in str(calls) + str(log)


async def test_responses_image_count_and_probe(gateway):
    async def model(request, body):
        return web.json_response(response_data(response_text("ok")))

    body = request_body(
        max_tokens=1,
        messages=[
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {"type": "url", "url": "https://example.org/img.png"},
                    },
                    {"type": "text", "text": "hello"},
                ],
            }
        ],
    )
    async with gateway(model, provider_api="openai_responses") as (client, calls):
        tokens = await client.post(MESSAGES + "/count_tokens", json=body)
        assert 1000 < (await tokens.json())["input_tokens"] < 1200 and not calls
        assert (await client.post(MESSAGES, json=body)).status == 200
        assert calls[0]["max_output_tokens"] == 16
        assert calls[0]["input"][0]["content"] == [
            {"type": "input_image", "image_url": "https://example.org/img.png"},
            {"type": "input_text", "text": "hello"},
        ]
        assert (
            await client.post(MESSAGES, json=request_body(stop_sequences=["STOP"]))
        ).status == 400


async def test_responses_stream_order_parallel_tools_and_terminal_without_done(gateway):
    final = response_data(response_text("你好"), response_tool(), response_tool("2"))
    upstream = upstream_stream(
        {"type": "response.created", "response": {"status": "in_progress"}},
        {"type": "response.reasoning_summary_text.delta", "delta": "not for the client"},
        {"type": "response.output_text.delta", "delta": "你"},
        {"type": "response.output_text.delta", "delta": "好"},
        {"type": "response.output_item.added", "output_index": 1, "item": response_tool(args="")},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": '{"x":'},
        {"type": "response.function_call_arguments.delta", "output_index": 1, "delta": "1}"},
        {"type": "response.output_item.done", "output_index": 1, "item": response_tool()},
        {"type": "response.completed", "response": final},
        done=False,
    )
    async with gateway(upstream, provider_api="openai_responses") as (client, calls):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert calls[0]["stream"] and "stream_options" not in calls[0]
        assert [e["index"] for e in result if e["type"] == "content_block_start"] == [0, 1, 2]
        assert [e["index"] for e in result if e["type"] == "content_block_stop"] == [0, 1, 2]
        assert [
            e["delta"]["text"] for e in result if e.get("delta", {}).get("type") == "text_delta"
        ] == ["你", "好"]
        assert "not for the client" not in str(result)
        assert result[-2]["delta"]["stop_reason"] == "tool_use"
        assert result[-2]["usage"]["output_tokens"] == 4
        assert result[-1]["type"] == "message_stop"


@pytest.mark.parametrize("terminal", ["interrupted", "failed", "malformed", "length", "refusal"])
async def test_responses_never_emit_unsafe_partial_tools(gateway, terminal):
    frames = [{"type": "response.function_call_arguments.delta", "delta": "{"}]
    if terminal == "failed":
        frames.append(
            {"type": "response.failed", "response": {"error": {"message": "private error"}}}
        )
    if terminal == "malformed":
        frames.append(
            {"type": "response.completed", "response": response_data(response_tool(args="{"))}
        )
    if terminal in ("length", "refusal"):
        reason = "max_output_tokens" if terminal == "length" else "content_filter"
        frames.append(
            {
                "type": "response.incomplete",
                "response": response_data(
                    response_tool(args="{"), status="incomplete", reason=reason
                ),
            }
        )
    async with gateway(upstream_stream(*frames, done=False), provider_api="openai_responses") as (
        client,
        _,
    ):
        result = await events(await client.post(MESSAGES, json=request_body(stream=True)))
        assert "private error" not in str(result) and "tool_use" not in str(result)
        if terminal in ("length", "refusal"):
            assert result[-2]["delta"]["stop_reason"] == (
                "max_tokens" if terminal == "length" else "refusal"
            )
        else:
            assert result[-1]["type"] == "error" and "message_stop" not in str(result)


async def test_responses_stream_emits_text_before_completion(gateway):
    release = asyncio.Event()

    async def model(request, payload):
        reply = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
        await reply.prepare(request)
        await reply.write(frame({"type": "response.output_text.delta", "delta": "先"}))
        await asyncio.wait_for(release.wait(), 3)
        await reply.write(
            frame({"type": "response.completed", "response": response_data(response_text("先后"))})
        )
        return reply

    async with gateway(model, provider_api="openai_responses") as (client, _):
        try:
            reply = await asyncio.wait_for(client.post(MESSAGES, json=request_body(stream=True)), 2)
            for expected in ("message_start", "content_block_start", "content_block_delta"):
                data = await asyncio.wait_for(reply.content.readuntil(b"\n\n"), 2)
                assert data.startswith(f"event: {expected}".encode())
            assert json.loads(data.split(b"data: ")[1])["delta"]["text"] == "先"
        finally:
            release.set()
        rest = await events(reply)
        assert rest[0]["delta"]["text"] == "后"
        assert rest[-1]["type"] == "message_stop"


@pytest.mark.parametrize("failure", ["malformed", "provider_error", "refusal", "incomplete"])
async def test_responses_terminal_status_and_redaction(gateway, failure):
    async def model(request, payload):
        if failure == "provider_error":
            return web.json_response({"error": {"message": "private detail"}}, status=400)
        if failure == "malformed":
            return web.json_response(response_data(response_tool(args="not valid json")))
        if failure == "refusal":
            refusal = {"type": "message", "content": [{"type": "refusal", "refusal": "declined"}]}
            return web.json_response(response_data(refusal, response_tool()))
        return web.json_response(
            response_data(response_tool(args="{"), status="incomplete", reason="max_output_tokens")
        )

    async with gateway(model, provider_api="openai_responses") as (client, calls):
        response = await client.post(MESSAGES, json=request_body())
        result = await response.json()
        assert "private detail" not in str(result) and len(calls) == 1
        if failure in ("refusal", "incomplete"):
            assert response.status == 200
            assert result["stop_reason"] == ("refusal" if failure == "refusal" else "max_tokens")
            assert not any(b["type"] == "tool_use" for b in result["content"])
        else:
            assert response.status == (400 if failure == "provider_error" else 502)


async def test_chat_tool_search_reference_and_probe_budget(gateway, monkeypatch):
    from agent_bridge.handlers import anthropic

    captured = []

    @asynccontextmanager
    async def stub(session, config, body):
        captured.append(body)

        class FakeUpstream:
            async def json(self, **kwargs):
                return {"choices": [{"finish_reason": "stop", "message": {"content": "ok"}}]}

        yield FakeUpstream()

    monkeypatch.setattr(anthropic, "model_request", stub)
    async with gateway(base_url="https://api.openai.com/v1", model="gpt-5.4") as (client, _):
        assert (await client.post(MESSAGES, json=request_body(max_tokens=1))).status == 200
        assert captured[-1]["max_completion_tokens"] == 16
        body = request_body()
        body["messages"] += [
            {
                "role": "assistant",
                "content": [
                    {"type": "tool_use", "id": "call_a", "name": "ToolSearch", "input": {}}
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "call_a",
                        "content": [{"type": "tool_reference", "tool_name": "Write"}],
                    }
                ],
            },
        ]
        assert (await client.post(MESSAGES, json=body)).status == 200
        assert "Write" in captured[-1]["messages"][-1]["content"]
        body["messages"][-1]["content"][0]["content"][0]["tool_name"] = "invalid name"
        assert (await client.post(MESSAGES, json=body)).status == 400
        assert len(captured) == 2
