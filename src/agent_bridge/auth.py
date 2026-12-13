"""Authenticate the gateway hop independently from the provider hop."""

import hmac

from aiohttp import web


def authenticated(request: web.Request, secret: str) -> bool:
    keys = request.headers.getall("x-api-key", [])
    for header in request.headers.getall("Authorization", []):
        scheme, _, value = header.partition(" ")
        if scheme.lower() != "bearer":
            return False
        keys.append(value)
    return bool(keys) and all(k.isascii() and hmac.compare_digest(k, secret) for k in keys)
