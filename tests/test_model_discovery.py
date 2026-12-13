"""Model discovery must use the configured transport and never make a chat request."""

import secrets

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from agent_bridge.gateway_config import gateway_from_mapping
from agent_bridge.providers.openai_chat import ModelListError, fetch_models


@pytest.fixture
def discovery(monkeypatch):
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.setenv("AGENT_BRIDGE_GATEWAY_KEY", secrets.token_hex())
    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex())

    def configure(url, **options):
        return gateway_from_mapping(
            {
                "gateway": {"provider": "custom"},
                "providers": {"custom": {"base_url": str(url), **options}},
            }
        )

    return configure


async def test_one_get_filters_duplicates_nonchat_and_unsafe_ids(discovery):
    seen = []

    async def models(request):
        seen.append(request.method)
        assert request.headers["Authorization"] == f"Bearer {config.upstream_key}"
        assert config.gateway_key not in str(request.headers)
        ids = [
            "qwen/qwen3:free",
            "deepseek-chat",
            "gpt-4.1",
            "deepseek-chat",
            "text-embedding-3-large",
            "whisper-1",
            "dall-e-3",
            "gpt-image-1",
            "gpt-4o-mini-transcribe",
            "tts-1",
            "omni-moderation-latest",
            "bad name",
            "model\nname",
            config.upstream_key,
            config.gateway_key,
            "",
            None,
            123,
            "x" * 201,
        ]
        return web.json_response({"data": [None, {}, *({"id": name} for name in ids)]})

    app = web.Application()
    app.router.add_get("/custom/v2/models", models)
    async with TestServer(app) as server:
        config = discovery(server.make_url("/custom/v2/"))
        assert await fetch_models(config) == ("deepseek-chat", "gpt-4.1", "qwen/qwen3:free")
    assert seen == ["GET"]


@pytest.mark.parametrize("use_env", [True, False])
async def test_models_really_use_the_proxy(discovery, monkeypatch, use_env):
    proxy_traffic = []

    async def proxy(request):
        proxy_traffic.append(request.raw_path)
        assert request.headers["Authorization"] == f"Bearer {config.upstream_key}"
        return web.json_response({"data": [{"id": "new-model"}]})

    app = web.Application()
    app.router.add_route("*", "/{path:.*}", proxy)
    async with TestServer(app) as server:
        url = str(server.make_url("/"))
        if use_env:
            monkeypatch.setenv("HTTP_PROXY", url)
            config = discovery("http://127.0.0.1:1/v1")
        else:
            monkeypatch.setenv("NO_PROXY", "*")
            config = discovery("http://127.0.0.1:1/v1", proxy={"url": url})
        assert await fetch_models(config) == ("new-model",)
        assert proxy_traffic == ["http://127.0.0.1:1/v1/models"]


@pytest.mark.parametrize("code", [401, 403, 404, 429, 500, 302, 200])
async def test_errors_do_not_leak_or_follow_redirects(discovery, code):
    paths = []

    async def failure(request):
        paths.append(request.path)
        return web.Response(status=code, text=config.upstream_key, headers={"Location": "/other"})

    app = web.Application()
    app.router.add_get("/{path:.*}", failure)
    async with TestServer(app) as server:
        config = discovery(server.make_url("/v1"))
        with pytest.raises(ModelListError) as exc:
            await fetch_models(config)
        assert config.upstream_key not in str(exc.value)
        assert paths == ["/v1/models"]


@pytest.mark.parametrize("payload", [{"data": []}, {"data": [{"id": "whisper-1"}]}])
async def test_no_available_chat_models_is_a_valid_empty_list(discovery, payload):
    async def empty(request):
        return web.json_response(payload)

    app = web.Application()
    app.router.add_get("/v1/models", empty)
    async with TestServer(app) as server:
        assert await fetch_models(discovery(server.make_url("/v1"))) == ()


async def test_model_response_size_is_limited(discovery):
    async def large(request):
        return web.json_response({"data": [{"id": "demo"}], "padding": "x" * (2 * 1024 * 1024)})

    app = web.Application()
    app.router.add_get("/v1/models", large)
    async with TestServer(app) as server:
        with pytest.raises(ModelListError):
            await fetch_models(discovery(server.make_url("/v1")))
