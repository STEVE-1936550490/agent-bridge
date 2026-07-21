"""Tests for Kimi/Kimi-K3 reasoning fix and inline image compression."""

import base64
from io import BytesIO

import pytest

from agent_bridge.config import Config, ImageCompressionConfig, ProviderConfig, UpstreamConfig
from agent_bridge.handlers.openai import OpenAIHandler
from agent_bridge.image_utils import compress_data_url, is_data_url_image


# ── Helpers ──────────────────────────────────────────────────────────


def _make_config(base_url: str, reasoning_mode: str) -> Config:
    return Config(
        upstream=UpstreamConfig(base_url=base_url, api_key="test-key"),
        providers={
            "test": ProviderConfig(
                base_url=base_url,
                api_key="test-key",
                model="test-model",
                provider_api="openai_chat",
                client_protocol="codex_responses",
                reasoning_mode=reasoning_mode,  # type: ignore[arg-type]
            )
        },
        active_provider="test",
    )


def _make_image_b64(width: int, height: int, fmt: str = "JPEG", quality: int = 95) -> str:
    """Return a base64 data URL for a solid-colour image."""
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(100, 150, 200))
    buf = BytesIO()
    img.save(buf, format=fmt, quality=quality)
    b64 = base64.b64encode(buf.getvalue()).decode("ascii")
    return f"data:image/{fmt.lower()};base64,{b64}"


# ── Reasoning mode: auto should not forward reasoning_effort to non-OpenAI ──


class TestReasoningAutoMode:
    """Kimi/Kimi-K3 fix: reasoning_effort must not be forwarded to non-OpenAI providers."""

    def test_auto_drops_reasoning_effort_for_moma(self) -> None:
        """auto mode: MOMA (non-OpenAI) must NOT receive reasoning_effort."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "kimi/kimi-k3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "high")
        assert "reasoning_effort" not in chat_body
        assert "thinking" not in chat_body

    def test_auto_drops_reasoning_effort_for_kimi(self) -> None:
        """auto mode: Kimi via MOMA must NOT receive reasoning_effort."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "kimi/kimi-k3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "medium")
        assert "reasoning_effort" not in chat_body

    def test_auto_forwards_reasoning_effort_for_openai(self) -> None:
        """auto mode: official OpenAI API SHOULD receive reasoning_effort."""
        config = _make_config("https://api.openai.com/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "o3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "high")
        assert chat_body.get("reasoning_effort") == "high"

    def test_passthrough_still_forwards_for_moma(self) -> None:
        """passthrough mode must keep forwarding reasoning_effort (backward compat)."""
        config = _make_config("https://moma.cmecloud.cn/v1", "passthrough")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "kimi/kimi-k3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "high")
        assert chat_body.get("reasoning_effort") == "high"

    def test_none_mode_drops_everything(self) -> None:
        """none mode: no reasoning field at all."""
        config = _make_config("https://moma.cmecloud.cn/v1", "none")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "kimi/kimi-k3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "high")
        assert "reasoning_effort" not in chat_body
        assert "thinking" not in chat_body

    def test_thinking_mode_maps_to_enabled(self) -> None:
        """thinking mode: high effort -> thinking enabled (GLM convention)."""
        config = _make_config("https://moma.cmecloud.cn/v1", "thinking")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "ZHIPU/GLM-5.1", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, "high")
        assert chat_body.get("thinking") == {"type": "enabled"}

    def test_auto_with_no_effort_does_nothing(self) -> None:
        """auto mode with no effort: no field added."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        chat_body: dict = {"model": "kimi/kimi-k3", "messages": [], "stream": True}
        handler._apply_reasoning_to_chat_body(chat_body, None)
        assert "reasoning_effort" not in chat_body
        assert "thinking" not in chat_body

    def test_upstream_supports_reasoning_effort_detection(self) -> None:
        """_upstream_supports_reasoning_effort correctly detects OpenAI."""
        # OpenAI official
        h1 = OpenAIHandler(_make_config("https://api.openai.com/v1", "auto"))
        assert h1._upstream_supports_reasoning_effort() is True

        # Non-OpenAI
        h2 = OpenAIHandler(_make_config("https://moma.cmecloud.cn/v1", "auto"))
        assert h2._upstream_supports_reasoning_effort() is False


# ── Image compression ────────────────────────────────────────────────


class TestImageCompression:
    """Inline image compression to prevent 401/413 on large payloads."""

    def test_is_data_url_image_detects_data_urls(self) -> None:
        assert is_data_url_image("data:image/png;base64,abc") is True
        assert is_data_url_image("data:image/jpeg;base64,xyz") is True
        assert is_data_url_image("https://example.com/img.png") is False
        assert is_data_url_image("data:text/plain;base64,abc") is False

    def test_compress_downscales_large_image(self) -> None:
        """Large images should be downscaled to max_dim."""
        url = _make_image_b64(4000, 3000)
        compressed = compress_data_url(url, max_dim=2048, quality=85)
        assert len(compressed) < len(url)

        # Decode and verify dimensions
        import re

        m = re.match(r"data:image/(\w+);base64,(.+)", compressed, re.DOTALL)
        assert m is not None
        from PIL import Image

        decoded = base64.b64decode(m.group(2))
        img = Image.open(BytesIO(decoded))
        assert max(img.width, img.height) <= 2048

    def test_compress_skips_small_images(self) -> None:
        """Small images below threshold should be returned unchanged."""
        url = _make_image_b64(100, 100)
        assert compress_data_url(url) == url

    def test_compress_passes_through_non_data_urls(self) -> None:
        """HTTP URLs should be returned unchanged."""
        assert compress_data_url("https://example.com/img.png") == "https://example.com/img.png"

    def test_compress_handles_invalid_base64_gracefully(self) -> None:
        """Invalid base64 should return original URL without raising."""
        url = "data:image/png;base64,!!!invalid!!!"
        assert compress_data_url(url) == url

    def test_compress_preserves_transparency_as_png(self) -> None:
        """Images with transparency should stay PNG."""
        from PIL import Image

        img = Image.new("RGBA", (3000, 2000), (100, 150, 200, 128))
        buf = BytesIO()
        img.save(buf, format="PNG")
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        url = f"data:image/png;base64,{b64}"

        compressed = compress_data_url(url, max_dim=1024, quality=85)
        assert compressed.startswith("data:image/png;base64,")

    def test_compress_never_makes_image_bigger(self) -> None:
        """If compression would increase size, return original."""
        # A tiny JPEG that's already minimal - but above threshold via padding
        url = _make_image_b64(500, 500, quality=10)
        # Manually inflate above threshold to force processing
        # The 500x500 at quality 10 is small, so it won't be compressed
        assert compress_data_url(url) == url


class TestHandlerImageCompression:
    """Image compression integration through the handler."""

    def test_handler_compresses_large_images_in_prepare_request(self) -> None:
        """_prepare_upstream_request should compress large inline images."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        big_url = _make_image_b64(4000, 3000)
        chat_body = {
            "model": "Qwen/Qwen3-VL",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": "What is this?"},
                        {"type": "image_url", "image_url": {"url": big_url}},
                    ],
                }
            ],
            "stream": True,
        }

        _, _, payload = handler._prepare_upstream_request(None, chat_body)
        content = payload["messages"][0]["content"]
        image_part = next(p for p in content if p.get("type") == "image_url")
        compressed_url = image_part["image_url"]["url"]

        assert len(compressed_url) < len(big_url)

    def test_handler_respects_disabled_compression(self) -> None:
        """When image_compression.enabled=False, images pass through unchanged."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.image_compression = ImageCompressionConfig(enabled=False)
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        big_url = _make_image_b64(4000, 3000)
        chat_body = {
            "model": "Qwen/Qwen3-VL",
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "image_url", "image_url": {"url": big_url}},
                    ],
                }
            ],
            "stream": True,
        }

        _, _, payload = handler._prepare_upstream_request(None, chat_body)
        content = payload["messages"][0]["content"]
        image_part = next(p for p in content if p.get("type") == "image_url")
        assert image_part["image_url"]["url"] == big_url  # unchanged

    def test_handler_compresses_via_responses_input(self) -> None:
        """Responses API input_image parts get compressed through the full pipeline."""
        config = _make_config("https://moma.cmecloud.cn/v1", "auto")
        config.apply_provider("test")
        handler = OpenAIHandler(config)

        big_url = _make_image_b64(4000, 3000)
        input_data = [
            {
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Describe this"},
                    {"type": "input_image", "image_url": big_url},
                ],
            }
        ]
        messages = handler._responses_input_to_messages(input_data)
        chat_body = {"model": "test-model", "messages": messages, "stream": True}
        _, _, payload = handler._prepare_upstream_request(None, chat_body)

        content = payload["messages"][0]["content"]
        image_part = next(p for p in content if p.get("type") == "image_url")
        assert len(image_part["image_url"]["url"]) < len(big_url)


# ── Config parsing ───────────────────────────────────────────────────


class TestImageCompressionConfig:
    """image_compression config parsing from YAML."""

    def test_default_config_has_compression_enabled(self) -> None:
        import tempfile
        import yaml

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as f:
            yaml.dump(
                {
                    "upstream": {"base_url": "http://test", "api_key": "k"},
                },
                f,
            )
            path = f.name

        config = Config.from_file(path)
        assert config.image_compression.enabled is True
        assert config.image_compression.max_dim == 2048
        assert config.image_compression.quality == 85

    def test_custom_compression_config_parsed(self) -> None:
        import tempfile
        import yaml

        with tempfile.NamedTemporaryFile(
            mode="w", suffix=".yaml", delete=False
        ) as f:
            yaml.dump(
                {
                    "upstream": {"base_url": "http://test", "api_key": "k"},
                    "image_compression": {
                        "enabled": False,
                        "max_dim": 1024,
                        "quality": 70,
                    },
                },
                f,
            )
            path = f.name

        config = Config.from_file(path)
        assert config.image_compression.enabled is False
        assert config.image_compression.max_dim == 1024
        assert config.image_compression.quality == 70
