"""Tests for observability compatibility helpers."""

import importlib

from aiohttp import web

import agent_bridge.observability as observability


def test_observability_falls_back_when_request_key_is_unavailable(monkeypatch) -> None:
    with monkeypatch.context() as patch:
        patch.delattr(web, "RequestKey", raising=False)
        reloaded = importlib.reload(observability)

        assert reloaded.REQ_MODEL == "model"
        assert reloaded.REQ_CLIENT_PROTOCOL == "client_protocol"

    importlib.reload(observability)


def test_token_usage_from_openai_fields() -> None:
    from agent_bridge.observability import TokenUsage

    usage = TokenUsage.from_usage_dict(
        {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}
    )
    assert usage.source == "upstream"
    assert usage.input_tokens == 10
    assert usage.output_tokens == 5
    assert usage.total_tokens == 15


def test_token_usage_from_anthropic_fields() -> None:
    from agent_bridge.observability import TokenUsage

    usage = TokenUsage.from_usage_dict({"input_tokens": 7, "output_tokens": 4})
    assert usage.source == "upstream"
    assert usage.input_tokens == 7
    assert usage.output_tokens == 4
    assert usage.total_tokens is None


def test_token_usage_from_non_dict_stays_unavailable() -> None:
    from agent_bridge.observability import TokenUsage

    assert TokenUsage.from_usage_dict(None).source == "unavailable"
    assert TokenUsage.from_usage_dict("not a dict").source == "unavailable"


def test_token_usage_from_empty_dict_stays_unavailable() -> None:
    from agent_bridge.observability import TokenUsage

    assert TokenUsage.from_usage_dict({}).source == "unavailable"


def test_token_usage_from_string_values_coerces() -> None:
    from agent_bridge.observability import TokenUsage

    usage = TokenUsage.from_usage_dict({"prompt_tokens": "12", "completion_tokens": "8"})
    assert usage.source == "upstream"
    assert usage.input_tokens == 12
    assert usage.output_tokens == 8


def test_format_timestamp_cst_uses_utc_plus_8() -> None:
    """UTC 07:00:23 should display as 15:00:23 (UTC+8)."""
    from agent_bridge.observability import format_timestamp_cst

    # 2026-07-06 07:00:23 UTC
    ts = 1783321223
    assert format_timestamp_cst(ts) == "2026-07-06 15:00:23"


def test_evaluate_token_warning_disabled_when_no_max() -> None:
    from agent_bridge.observability import evaluate_token_warning

    assert evaluate_token_warning(100, 0, 0.8) == "disabled"
    assert evaluate_token_warning(None, 0, 0.8) == "disabled"


def test_evaluate_token_warning_disabled_when_no_input() -> None:
    from agent_bridge.observability import evaluate_token_warning

    assert evaluate_token_warning(None, 100000, 0.8) == "disabled"


def test_evaluate_token_warning_ok() -> None:
    from agent_bridge.observability import evaluate_token_warning

    assert evaluate_token_warning(50000, 100000, 0.8) == "ok"
    assert evaluate_token_warning(79999, 100000, 0.8) == "ok"


def test_evaluate_token_warning_approaching() -> None:
    from agent_bridge.observability import evaluate_token_warning

    assert evaluate_token_warning(80000, 100000, 0.8) == "approaching"
    assert evaluate_token_warning(99999, 100000, 0.8) == "approaching"


def test_evaluate_token_warning_exceeded() -> None:
    from agent_bridge.observability import evaluate_token_warning

    assert evaluate_token_warning(100000, 100000, 0.8) == "exceeded"
    assert evaluate_token_warning(150000, 100000, 0.8) == "exceeded"


def test_request_log_to_dict_includes_latency_s_and_cst_timestamp() -> None:
    from agent_bridge.observability import RequestLog

    log = RequestLog(
        request_id="req_test",
        timestamp=1783321223,  # 2026-07-06 07:00:23 UTC
        method="POST",
        path="/v1/responses",
        status=200,
        latency_ms=2345.67,
        provider="test",
        model="ZHIPU/GLM-5.1",
        endpoint="/v1/responses",
        client_protocol="codex_responses",
        provider_protocol="openai_chat",
        stream_state="complete",
        token_warning="approaching",
    )
    d = log.to_dict()
    assert d["latency_s"] == 2.35
    assert d["timestamp_iso"] == "2026-07-06 15:00:23"
    assert d["token_warning"] == "approaching"


def test_build_token_warning_text_returns_none_for_ok() -> None:
    from agent_bridge.observability import build_token_warning_text

    assert build_token_warning_text("ok", 50, 100) is None


def test_build_token_warning_text_returns_none_for_disabled() -> None:
    from agent_bridge.observability import build_token_warning_text

    assert build_token_warning_text("disabled", 50, 0) is None


def test_build_token_warning_text_for_approaching() -> None:
    from agent_bridge.observability import build_token_warning_text

    text = build_token_warning_text("approaching", 85000, 100000)
    assert text is not None
    assert "AgentBridge" in text
    assert "85000" in text
    assert "100000" in text
    assert "85%" in text
    assert "接近" in text


def test_build_token_warning_text_for_exceeded() -> None:
    from agent_bridge.observability import build_token_warning_text

    text = build_token_warning_text("exceeded", 120000, 100000)
    assert text is not None
    assert "AgentBridge" in text
    assert "120000" in text
    assert "100000" in text
    assert "已超出" in text
