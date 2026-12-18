"""The only outbound HTTP path used by the Messages gateway."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
from aiohttp import web

from ..gateway_config import GatewayConfig, valid_identifier
from ..gateway_errors import GatewayError

SESSION = web.AppKey("gateway_session", aiohttp.ClientSession)
MODEL_LIST_LIMIT = 2 * 1024 * 1024
# The models endpoint advertises IDs, not endpoint support. Hide common
# specialist models without requiring a particular chat-model prefix.
NON_CHAT = re.compile(
    r"(?:^|/)(?:dall-e|whisper|tts|sora|babbage|davinci|gpt-image|chatgpt-image)(?:-|$)"
    r"|(?:^|[-/])(?:embedding|embeddings|moderation|realtime|transcribe|tts)(?:-|$)",
    re.IGNORECASE,
)


class ModelListError(Exception):
    """The desktop can explain this status without reflecting an upstream response."""

    def __init__(self, status: int = 0) -> None:
        super().__init__("Could not retrieve model list")
        self.status = status


async def fetch_models(config: GatewayConfig) -> tuple[str, ...]:
    """One explicit, bounded discovery request, independent of the local alias list."""
    timeout = aiohttp.ClientTimeout(total=15, connect=8)
    try:
        async with aiohttp.ClientSession(
            timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()
        ) as session:
            async with session.get(
                f"{config.base_url}/models",
                headers={"Authorization": f"Bearer {config.upstream_key}"},
                proxy=config.proxy,
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise ModelListError(response.status)
                raw = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    raw.extend(chunk)
                    if len(raw) > MODEL_LIST_LIMIT:
                        raise ModelListError()
        data = json.loads(raw)
    except TimeoutError:
        raise ModelListError(504) from None
    except (aiohttp.ClientError, OSError):
        raise ModelListError(502) from None
    except (ValueError, RecursionError):
        raise ModelListError() from None
    if not isinstance(data, dict) or not isinstance(data.get("data"), list):
        raise ModelListError()
    ids = set()
    for row in data["data"]:
        model = row.get("id") if isinstance(row, dict) else None
        if (
            isinstance(model, str)
            and valid_identifier(model)
            and model not in (config.gateway_key, config.upstream_key)
            and not NON_CHAT.search(model)
        ):
            ids.add(model)
    return tuple(sorted(ids, key=str.casefold))


async def connection_pool(app: web.Application) -> AsyncIterator[None]:
    timeout = aiohttp.ClientTimeout(total=None, connect=30, sock_read=300)
    # Explicit resolution avoids .netrc, platform-specific discovery, and silent
    # fallback to direct traffic when an environment proxy is unsupported.
    async with aiohttp.ClientSession(
        timeout=timeout, trust_env=False, cookie_jar=aiohttp.DummyCookieJar()
    ) as session:
        app[SESSION] = session
        yield


def provider_error(status: int) -> GatewayError:
    if status in (400, 422):
        return GatewayError("Model provider rejected the request")
    if status == 413:
        return GatewayError("Request is too large", 413, "request_too_large")
    if status == 429:
        return GatewayError("Model provider rate limit reached", 429, "rate_limit_error")
    if status in (503, 529):
        return GatewayError("Model provider is overloaded", status, "overloaded_error")
    if status in (408, 504):
        return GatewayError("Model provider timed out", 504, "api_error")
    # In particular, upstream authentication errors must not look like a bad
    # gateway credential, or echo the original OpenAI error and key fragment.
    return GatewayError("Model provider unavailable", 502, "api_error")


@asynccontextmanager
async def model_request(
    session: aiohttp.ClientSession, config: GatewayConfig, body: dict[str, Any]
) -> AsyncIterator[aiohttp.ClientResponse]:
    responses = config.api_for(body["model"]) == "openai_responses"
    endpoint = "responses" if responses else "chat/completions"
    try:
        async with session.post(
            f"{config.base_url}/{endpoint}",
            headers={"Authorization": f"Bearer {config.upstream_key}"},
            json=body,
            proxy=config.proxy,
            allow_redirects=False,
            # Responses terminal events can contain the entire generated message.
            read_bufsize=8 * 1024 * 1024 if responses else 65536,
        ) as response:
            if response.status != 200:
                raise provider_error(response.status)
            yield response
    except asyncio.TimeoutError:
        raise provider_error(504) from None
    except ConnectionResetError:
        # A downstream write can fail inside the context after headers were sent.
        raise
    except aiohttp.ClientError:
        raise provider_error(502) from None
