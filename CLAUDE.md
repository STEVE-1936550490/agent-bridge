# CLAUDE.md

This file gives repository-specific guidance.

## Project

AgentBridge has an independent Anthropic Messages gateway and a Codex proxy. The public CLI is
`agent-bridge`; the Python package is `agent_bridge`.

> Claude Code client support has been **removed** due to user-data-leak
> concerns. The gateway serves Claude Desktop over HTTP and does not launch a client.

Legacy compatibility remains for migration only:

- `moma-proxy` CLI
- `moma` shortcut command
- `moma_proxy` Python import wrapper

Prefer new names in all new code, tests, and docs.

## Current Stable Paths

- Desktop GUI or `agent-bridge gw` on 127.0.0.1:17682 serves Anthropic Messages
  through OpenAI Chat Completions with independent authentication.
- Codex client protocol (Responses stream) -> OpenAI Chat Completions provider
  protocol

GLM-5.x is one OpenAI Chat Completions-compatible provider profile.

## Provider Model Override

When a provider is selected with `-p <platform>`, the proxy **overrides** the
client-sent model with the provider's configured model. This ensures that
switching providers takes effect regardless of what model the client profile
hardcodes. The `run` command also syncs the provider's model to the Codex
profile before launching the client.

## Token Usage Warning

Config supports `max_input_tokens` (provider-level or global) and
`token_warning_ratio` (default 0.85). When the upstream reports input tokens,
the proxy evaluates whether they approach or exceed the limit and sets a
`token_warning` field (`ok`, `approaching`, `exceeded`, `disabled`) on the
request log and dashboard.

## Dashboard

- Time is displayed in UTC+8 (Asia/Shanghai): `2026-07-06 15:00:23`
- Latency is shown in seconds with 2 decimal places
- Tokens column shows input / output / total

## Development Commands

```bash
pip install -e ".[dev]"
pytest tests -v
python -m agent_bridge --config config.yaml
agent-bridge
```

## Codex Profile

AgentBridge registers a Codex profile named `agent_bridge`. The legacy `moma`
command remains as a wrapper that launches this profile. The managed Codex
provider should be named `agent_bridge` and point to:

```text
http://127.0.0.1:17681/v1
```

The Codex-side env key is a dummy client-side key. The real upstream provider key
comes from `config.yaml`.

## Package Layout

```text
src/agent_bridge/      # main implementation
src/moma_proxy/        # compatibility import and python -m wrapper only
tests/
```

## Notes

- Keep protocol transforms isolated and testable.
- Do not commit `config.yaml`, `config_old.yaml`, local Codex settings, or API keys.
- Preserve Codex behavior when changing provider support.
