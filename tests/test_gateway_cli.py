"""Exercise the CLI with the real gateway, replacing only the blocking server loop."""

import secrets

import pytest
import yaml
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from agent_bridge.config import Config
from agent_bridge.main import main


@pytest.fixture
def launch(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.delenv("AGENT_BRIDGE_CONFIG", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    key = secrets.token_hex()
    monkeypatch.setenv("AGENT_BRIDGE_GATEWAY_KEY", key)
    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex())
    result = {}

    def capture(app, **kwargs):
        result.update(app=app, **kwargs)

    monkeypatch.setattr(web, "run_app", capture)
    return result, key


async def test_short_command_uses_separate_listener_even_with_old_config(launch, tmp_path):
    out, key = launch
    path = tmp_path / "config.yaml"
    legacy = "server: {host: 0.0.0.0, port: 17681}\nupstream: {base_url: https://example.org}\n"
    path.write_text(legacy)
    assert main(["gw"]) == 0
    assert (out["host"], out["port"]) == ("127.0.0.1", 17682)
    assert out["access_log"] is None
    assert not (tmp_path / "codex").exists()
    assert path.read_text() == legacy
    async with TestClient(TestServer(out["app"])) as client:
        assert (await client.get("/health")).status == 200
        for method, route in [
            ("get", "/v1/models"),
            ("post", "/v1/messages"),
            ("get", "/logs"),
            ("post", "/v1/messages/count_tokens"),
        ]:
            for headers in [{}, {"x-api-key": "wrong"}, {"Authorization": "Bearer invalid"}]:
                error = await client.request(method, route, headers=headers)
                assert error.status == 401
                assert (await error.json())["error"]["type"] == "authentication_error"
        for headers in [{"x-api-key": key}, {"Authorization": f"Bearer {key}"}]:
            response = await client.get("/v1/models", headers=headers)
            assert response.status == 200
            assert response.headers["request-id"]
            data = await response.json()
            assert data["first_id"] == data["last_id"] == "claude-sonnet-4-6"
            assert data["data"][0]["type"] == "model"
            assert "gpt-5" in data["data"][0]["display_name"]
            assert data["has_more"] is False
            assert (await client.post("/v1/responses", headers=headers)).status == 404


async def test_no_file_needed_and_env_selects_gpt(launch, monkeypatch):
    out, key = launch
    monkeypatch.setenv("OPENAI_MODEL", "gpt-4.1")
    monkeypatch.setattr("agent_bridge.config._find_config_near_package", lambda name: None)
    assert main(["gateway"]) == 0
    async with TestClient(TestServer(out["app"])) as client:
        models = await client.get("/v1/models", headers={"x-api-key": key})
        assert "gpt-4.1" in (await models.json())["data"][0]["display_name"]


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "AGENT_BRIDGE_GATEWAY_KEY"])
def test_missing_secret_fails_closed(launch, name, monkeypatch, capsys):
    out, _ = launch
    monkeypatch.delenv(name)
    assert main(["gateway"]) == 1
    assert not out
    assert name in capsys.readouterr().err


def test_secret_reuse_rejected(launch, monkeypatch, capsys):
    out, key = launch
    monkeypatch.setenv("OPENAI_API_KEY", key)
    assert main(["gateway"]) == 1
    assert not out
    assert key not in capsys.readouterr().err


def test_gateway_rejects_invalid_or_missing_configuration(launch, tmp_path, capsys):
    out, _ = launch
    path = tmp_path / "custom.yaml"
    assert main(["gw", "-c", str(path)]) == 1
    for text in [
        "gateway: {provider: missing}",
        "gateway: {models: []}",
        "gateway: {port: 99999}",
        "gateway: [invalid",
        "gateway: {provider: local}\nproviders: {local: {api_key: secret-value}}",
        "gateway: {provider: local}\nproviders: {local: {proxy: {url: 'bad://secret-value'}}}",
    ]:
        path.write_text(text)
        assert main(["gateway", "-c", str(path)]) == 1
    assert not out
    assert "secret-value" not in capsys.readouterr().err


async def test_shared_config_and_pagination(launch, tmp_path, monkeypatch):
    out, key = launch
    path = tmp_path / "shared.yaml"
    path.write_text(
        yaml.safe_dump(
            {
                "active_provider": "legacy",
                "providers": {
                    "legacy": {"base_url": "https://example.org/v1", "model": "existing"},
                    "gpt": {
                        "base_url": "https://api.openai.com/v1",
                        "model": "gpt-5",
                        "api_key_env": "OPENAI_API_KEY",
                        "proxy": {"use_env": False},
                    },
                },
                "gateway": {
                    "provider": "gpt",
                    "port": 19080,
                    "models": {"alias-a": "gpt-5", "alias-b": "gpt-4.1"},
                },
            }
        )
    )
    monkeypatch.setenv("AGENT_BRIDGE_CONFIG", str(path))
    assert main(["gw"]) == 0
    assert out["port"] == 19080
    assert Config.from_file(path).default_model == "existing"
    async with TestClient(TestServer(out["app"])) as client:
        first = await client.get("/v1/models?limit=1", headers={"x-api-key": key})
        page = await first.json()
        assert page["first_id"] == page["last_id"] == "alias-a"
        assert page["has_more"]
        last = await client.get("/v1/models?after_id=alias-a", headers={"x-api-key": key})
        assert (await last.json())["first_id"] == "alias-b"


def test_template_works_for_both_modes_and_ignores_upstream_secrets(launch):
    from pathlib import Path

    from agent_bridge.gateway_config import load_gateway_config

    path = Path(__file__).resolve().parents[1] / "config.yaml.example"
    legacy = Config.from_file(path)
    gateway = load_gateway_config(str(path))
    assert gateway.host == "127.0.0.1"
    assert gateway.port != legacy.server.port
    assert gateway.provider != legacy.active_provider
    assert gateway.upstream_key not in repr(gateway)
    assert gateway.gateway_key not in repr(gateway)


def test_credentials_cannot_be_published_or_logged_as_model_metadata(
    launch, tmp_path, monkeypatch, capsys
):
    out, key = launch
    secret = secrets.token_hex()
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    path = tmp_path / "gateway.yaml"
    for model in [secret, key]:
        path.write_text(yaml.safe_dump({"gateway": {"models": {"label": model}}}))
        assert main(["gateway", "-c", str(path)]) == 1
    assert not out
    err = capsys.readouterr().err
    assert secret not in err and key not in err


def test_custom_token_field_in_shared_configuration(launch, tmp_path):
    from agent_bridge.gateway_config import load_gateway_config

    path = tmp_path / "custom.yaml"
    for name in ("max_tokens", "max_completion_tokens", "model"):
        path.write_text(
            yaml.safe_dump(
                {
                    "gateway": {"provider": "custom"},
                    "providers": {
                        "custom": {
                            "base_url": "https://provider.example/v1",
                            "max_tokens_field": name,
                            "model": "my-model",
                        }
                    },
                }
            )
        )
        if name == "model":
            with pytest.raises(ValueError, match="max_tokens_field"):
                load_gateway_config(str(path))
        else:
            assert Config.from_file(path).default_model == "my-model"
            assert load_gateway_config(str(path)).max_tokens_field == name
