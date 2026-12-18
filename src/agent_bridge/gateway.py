"""An isolated Anthropic API listener. No client process or profile is involved."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable

from aiohttp import web

from .auth import authenticated
from .gateway_config import OPENAI_BASE_URL, GatewayConfig
from .gateway_errors import GatewayError
from .handlers.anthropic import count_tokens, messages
from .observability import (
    APP_CONFIG,
    APP_REQUEST_LOGS,
    REQ_MODEL,
    REQ_REQUEST_ID,
    REQ_STREAM_STATE,
    REQ_TOKEN_USAGE,
    RequestLog,
    RequestLogStore,
    TokenUsage,
    evaluate_token_warning,
    new_request_id,
)
from .providers.openai_chat import connection_pool

logger = logging.getLogger(__name__)


@web.middleware
async def gateway_middleware(
    request: web.Request, handler: Callable[[web.Request], Awaitable[web.StreamResponse]]
) -> web.StreamResponse:
    config = request.app[APP_CONFIG]
    request_id = new_request_id()
    request[REQ_REQUEST_ID] = request_id
    started = time.monotonic()
    timestamp = time.time()
    status = 500
    error = None
    try:
        if request.path != "/health" and not authenticated(request, config.gateway_key):
            raise GatewayError("Invalid gateway credentials", 401, "authentication_error")
        if request.path.startswith("/v1/") and request.headers.get("anthropic-version") not in (
            None,
            "2023-06-01",
            "2026-10-21",
        ):
            raise GatewayError("Unsupported anthropic-version")
        response = await handler(request)
        status = response.status
        if not response.prepared:
            response.headers["request-id"] = request_id
            response.headers["X-Request-ID"] = request_id
        return response
    except (asyncio.CancelledError, ConnectionResetError):
        status = 499
        request[REQ_STREAM_STATE] = "disconnected"
        raise
    except Exception as exc:
        if isinstance(exc, GatewayError):
            error = exc
        elif isinstance(exc, web.HTTPRequestEntityTooLarge):
            error = GatewayError("Request is too large", 413, "request_too_large")
        elif isinstance(exc, web.HTTPException):
            error = GatewayError("Unknown endpoint or method", exc.status, "not_found_error")
        else:
            error = GatewayError("Internal gateway error", 500, "api_error")
        status = error.status
        return web.json_response(
            error.payload(request_id),
            status=status,
            headers={"request-id": request_id, "X-Request-ID": request_id},
        )
    finally:
        # Trust only route templates and configured model names, never request metadata.
        route = request.match_info.route.resource
        if route and route.canonical.startswith("/v1/"):
            usage = request.get(REQ_TOKEN_USAGE, TokenUsage())
            log = RequestLog(
                request_id=request_id,
                timestamp=timestamp,
                method=request.method,
                path=route.canonical,
                endpoint=route.canonical,
                status=status,
                latency_ms=round((time.monotonic() - started) * 1000, 2),
                provider=config.provider,
                model=request.get(REQ_MODEL, ""),
                client_protocol="anthropic_messages",
                provider_protocol=config.api_for(request.get(REQ_MODEL, "")),
                stream_state=request.get(REQ_STREAM_STATE, "error" if error else "complete"),
                error=error.kind if error else None,
                token_usage=usage,
                token_warning=evaluate_token_warning(
                    usage.input_tokens, config.max_input_tokens, config.token_warning_ratio
                ),
            )
            request.app[APP_REQUEST_LOGS].append(log)
            logger.info("gateway_request %s", log.to_dict())


async def models(request: web.Request) -> web.Response:
    config = request.app[APP_CONFIG]
    aliases = config.models
    label = "OpenAI" if config.base_url == OPENAI_BASE_URL else "AgentBridge"
    ids = list(aliases)
    after = request.query.get("after_id")
    before = request.query.get("before_id")
    try:
        limit = int(request.query.get("limit", "20"))
        if not 1 <= limit <= 1000 or (before and after):
            raise ValueError
        if before:
            rows = ids[: ids.index(before)]
            page = rows[-limit:]
        else:
            rows = ids[ids.index(after) + 1 :] if after else ids
            page = rows[:limit]
    except ValueError:
        raise GatewayError("Invalid model pagination parameters") from None
    return web.json_response(
        {
            "data": [
                {
                    "id": alias,
                    "type": "model",
                    "display_name": f"{label} · {aliases[alias]}",
                    "created_at": "1970-01-01T00:00:00Z",
                    "lifecycle": "active",
                }
                for alias in page
            ],
            "has_more": len(rows) > limit,
            "first_id": page[0] if page else None,
            "last_id": page[-1] if page else None,
        }
    )


async def health(request: web.Request) -> web.Response:
    return web.json_response({"status": "healthy"})


async def logs(request: web.Request) -> web.Response:
    return web.json_response({"data": request.app[APP_REQUEST_LOGS].list(limit=100)})


def create_gateway(config: GatewayConfig) -> web.Application:
    app = web.Application(middlewares=[gateway_middleware], client_max_size=32 * 1024 * 1024)
    app[APP_CONFIG] = config
    app[APP_REQUEST_LOGS] = RequestLogStore()
    app.cleanup_ctx.append(connection_pool)
    app.router.add_post("/v1/messages", messages)
    app.router.add_post("/v1/messages/count_tokens", count_tokens)
    app.router.add_get("/v1/models", models)
    app.router.add_get("/health", health)
    app.router.add_get("/logs", logs)
    return app


def run_gateway(config: GatewayConfig) -> None:
    web.run_app(
        create_gateway(config),
        host=config.host,
        port=config.port,
        access_log=None,
        handler_cancellation=True,
    )
