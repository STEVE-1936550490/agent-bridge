"""Standalone gateway configuration. Never fall back to the active Codex provider."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from urllib.request import proxy_bypass_environment  # type: ignore[attr-defined]
from urllib.request import getproxies_environment

import yaml

from .config import resolve_config_path

OPENAI_BASE_URL = "https://api.openai.com/v1"
DEFAULT_MODEL_ALIAS = "claude-sonnet-4-6"


@dataclass(frozen=True)
class GatewayConfig:
    host: str
    port: int
    provider: str
    base_url: str
    models: dict[str, str]
    gateway_key: str = field(repr=False)
    upstream_key: str = field(repr=False)
    proxy: str | None = field(repr=False)
    max_input_tokens: int = 0
    token_warning_ratio: float = 0.85
    max_tokens_field: str = "max_completion_tokens"
    provider_api: str = "auto"

    def api_for(self, model: str) -> str:
        """Resolve after alias lookup so a single gateway can serve mixed models."""
        if self.provider_api != "auto":
            return self.provider_api
        if self.base_url == OPENAI_BASE_URL and re.match(r"^gpt-6(?:[.-]|$)", model):
            return "openai_responses"
        return "openai_chat"


def _mapping(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ValueError("Expected a YAML mapping")
    return value


def _secret(name: str, credentials: Mapping[str, str]) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
        raise ValueError("Expected a credential environment variable name")
    value = credentials.get(name, "")
    if not value or not value.isascii() or not value.isprintable() or " " in value:
        raise ValueError(f"Set {name} to a non-empty, printable API key")
    return value


def _validate_url(value: str, *, proxy: bool = False) -> None:
    try:
        if not isinstance(value, str) or any(c.isspace() for c in value):
            raise ValueError
        parts = urlsplit(value)
        if not parts.hostname or parts.port == 0 or parts.query or parts.fragment:
            raise ValueError
        if parts.scheme not in ("http", "https"):
            raise ValueError
        if proxy:
            if parts.path not in ("", "/"):
                raise ValueError
        elif parts.username is not None or (
            parts.scheme != "https" and parts.hostname not in {"127.0.0.1", "localhost", "::1"}
        ):
            raise ValueError
    except ValueError:
        label = "proxy URL" if proxy else "upstream base_url (use HTTPS or loopback)"
        raise ValueError(f"Invalid {label}") from None


def resolve_proxy(base_url: str, settings: dict[str, Any]) -> str | None:
    """Resolve once, without consulting OS proxy settings or netrc."""
    if set(settings) - {"url", "use_env"} or type(settings.get("use_env", True)) is not bool:
        raise ValueError("Expected proxy.url and/or boolean proxy.use_env")
    proxy = settings.get("url")
    if proxy is None and settings.get("use_env", True):
        proxies = getproxies_environment()
        target = urlsplit(base_url)
        if not proxy_bypass_environment(target.netloc, proxies):
            proxy = proxies.get(target.scheme) or proxies.get("http")
    if proxy is not None:
        _validate_url(proxy, proxy=True)
    return proxy


def valid_identifier(value: object) -> bool:
    return isinstance(value, str) and bool(re.fullmatch(r"[\w./:+-]{1,200}", value, re.ASCII))


def _identifier(value: str) -> str:
    if not valid_identifier(value):
        raise ValueError("Invalid gateway provider or model name")
    return value


def load_gateway_config(
    path: str | None = None, *, host: str | None = None, port: int | None = None
) -> GatewayConfig:
    explicit = path or os.environ.get("AGENT_BRIDGE_CONFIG")
    file = Path(explicit).expanduser() if explicit else resolve_config_path()
    try:
        data = (
            _mapping(yaml.safe_load(file.read_text(encoding="utf-8")))
            if file.exists() or explicit
            else {}
        )
    except (OSError, UnicodeError, yaml.YAMLError, RecursionError):
        # YAML parser exceptions can include entire lines containing secrets.
        raise ValueError("Cannot read configuration. Check the file path and YAML syntax") from None

    return gateway_from_mapping(data, host=host, port=port)


def gateway_from_mapping(
    data: dict[str, Any],
    *,
    host: str | None = None,
    port: int | None = None,
    credentials: Mapping[str, str] | None = None,
) -> GatewayConfig:
    gateway = _mapping(data.get("gateway", {}))
    name = _identifier(gateway.get("provider", "openai_gpt"))
    providers = _mapping(data.get("providers", {}))
    if "provider" in gateway and name not in providers:
        raise ValueError("Unknown gateway provider")
    provider = _mapping(providers.get(name, {})) if "gateway" in data else {}
    provider_api = provider.get("provider_api", "auto")
    if provider_api not in ("auto", "openai_chat", "openai_responses"):
        raise ValueError("Gateway requires auto, openai_chat or openai_responses")
    if "api_key" in provider or "api_key" in gateway:
        raise ValueError("Gateway credentials must use api_key_env")

    # GUI edits are scoped to a single endpoint. Never export them to os.environ.
    credentials = os.environ if credentials is None else credentials
    gateway_key = _secret(gateway.get("api_key_env", "AGENT_BRIDGE_GATEWAY_KEY"), credentials)
    upstream_key = _secret(provider.get("api_key_env", "OPENAI_API_KEY"), credentials)
    if gateway_key == upstream_key:
        raise ValueError("Use different credentials for the gateway and model provider")
    base_url = provider.get("base_url", OPENAI_BASE_URL)
    _validate_url(base_url)
    max_tokens_field = provider.get("max_tokens_field", "max_completion_tokens")
    if max_tokens_field not in ("max_tokens", "max_completion_tokens"):
        raise ValueError("Invalid provider max_tokens_field")
    proxy = resolve_proxy(base_url, _mapping(provider.get("proxy", {})))
    model = provider.get("model", os.environ.get("OPENAI_MODEL", "gpt-5"))
    models = _mapping(gateway.get("models", {DEFAULT_MODEL_ALIAS: model}))
    if not models:
        raise ValueError("Configure at least one gateway model")
    aliases = {_identifier(alias): _identifier(target) for alias, target in models.items()}
    if {name, *aliases, *aliases.values()} & {gateway_key, upstream_key}:
        raise ValueError("A credential was entered as a provider or model name")
    address = gateway.get("host", "127.0.0.1") if host is None else host
    port = gateway.get("port", 17682) if port is None else port
    if (
        not isinstance(address, str)
        or not address.strip()
        or type(port) is not int
        or not 1 <= port <= 65535
    ):
        raise ValueError("Invalid gateway listen address or port")
    limit = provider.get("max_input_tokens", data.get("max_input_tokens", 0))
    ratio = data.get("token_warning_ratio", 0.85)
    if type(limit) is not int or limit < 0 or type(ratio) not in (int, float) or not 0 < ratio <= 1:
        raise ValueError("Invalid token warning settings")
    return GatewayConfig(
        host=address,
        port=port,
        provider=name,
        base_url=base_url.rstrip("/"),
        models=aliases,
        gateway_key=gateway_key,
        upstream_key=upstream_key,
        proxy=proxy,
        max_input_tokens=limit,
        token_warning_ratio=ratio,
        max_tokens_field=max_tokens_field,
        provider_api=provider_api,
    )
