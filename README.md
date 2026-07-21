# AgentBridge

AgentBridge 是本地 agent gateway，用一个 CLI 管理 Codex 到不同模型供应商的协议转换、启动和观测。

> ⚠️ Claude Code 支持已移除。由于 Claude Code 存在用户信息泄露风险，AgentBridge 不再提供 Claude Code 客户端集成。仅保留 Codex 作为 agent 客户端。

当前主稳定路径：

```text
Codex /v1/responses -> AgentBridge -> OpenAI Chat Completions provider
```

GLM-5.x 属于 OpenAI Chat Completions 兼容 provider。AgentBridge 会处理 GLM streaming 中的 `reasoning_content` / `content` 分离，并输出 Codex 可用的 Responses stream。

## 命名

| 名称 | 当前用途 |
|------|----------|
| `AgentBridge` | 产品名 |
| `agent-bridge` | 主 CLI |
| `agent_bridge` | Python 主包名 |
| `moma-proxy` | 旧 CLI 兼容入口，仍可用但不推荐新文档使用 |
| `moma_proxy` | 旧 Python 包名兼容 wrapper，迁移期保留 |
| `moma` | 旧快捷命令：运行 Codex 的 `agent_bridge` profile |

新安装和新脚本都应该使用 `agent-bridge` / `agent_bridge`。

## 快速开始

### 1. 安装项目

Conda 推荐：

```bash
conda create -n agent_bridge python=3.11 -y
conda activate agent_bridge
git clone https://github.com/STEVE-1936550490/agent-bridge.git
cd agent-bridge
pip install -e ".[dev]"
```

Windows PowerShell 如果 `npm` 被执行策略拦截，请用 `npm.cmd`。

旧环境升级时建议先清掉旧包名元数据，再安装新包名：

```bash
pip uninstall -y moma-proxy
pip install -e ".[dev]"
```

### 2. 检查本地工具

```bash
agent-bridge install
```

需要自动安装 Codex CLI：

```bash
agent-bridge install --install-codex-cli
```

Windows 可手动安装：

```powershell
npm.cmd install -g @openai/codex --registry https://registry.npmmirror.com
```

### 3. 配置 provider

推荐 provider 命名格式：`<平台>_<模型简称>`，例如 `moma_glm51`、`moma_glm52`。

交互式配置：

```bash
agent-bridge configure --config config.yaml
```

脚本式配置：

```bash
agent-bridge configure --config config.yaml --no-interactive \
  --provider moma_glm51 \
  --base-url "https://moma.cmecloud.cn/v1" \
  --api-key-env AGENT_BRIDGE_API_KEY \
  --model "ZHIPU/GLM-5.1" \
  --provider-api openai_chat \
  --client-protocol codex_responses
```

`api_key_env` 填环境变量名，不是 key 本身：

```yaml
api_key_env: API_KEY
```

如果要直接写 key，用：

```yaml
api_key: your-real-api-key
```

`config.yaml` 已被 `.gitignore` 忽略，不会提交到 Git。

### 4. 日常启动

启动代理并进入 Codex：

```bash
agent-bridge
```

等价显式命令：

```bash
agent-bridge start
```

指定 provider：

```bash
agent-bridge run -p moma_glm51
```

切换到其他 provider（model 会自动同步到 Codex profile）：

```bash
agent-bridge run -p moma_glm52
```

透传 Codex 参数：

```bash
agent-bridge run -p moma_glm51 exec "只输出 OK"
```

只启动代理用于调试：

```bash
agent-bridge serve --config config.yaml -p moma_glm51
```

健康检查：

```bash
curl http://127.0.0.1:17681/health
```

## 配置示例

一个 provider = 一个"平台 + 模型"组合。所有 provider 共用同一套字段，
区别只在于上游模型本身是否支持图像等能力——代理会自动透传多模态内容，
**不需要为视觉模型加额外开关**。

```yaml
active_provider: "moma_glm52"
default_model: "ZHIPU/GLM-5.2"

providers:
  # ── 纯文本对话模型 ──
  # GLM-5.x：擅长中文对话和推理，不支持图像输入。
  moma_glm52:
    base_url: "https://moma.cmecloud.cn/v1"
    api_key_env: "AGENT_BRIDGE_API_KEY"
    model: "ZHIPU/GLM-5.2"
    provider_api: "openai_chat"
    client_protocol: "codex_responses"
    reasoning_mode: "auto"

  moma_glm51:
    base_url: "https://moma.cmecloud.cn/v1"
    api_key_env: "AGENT_BRIDGE_API_KEY"
    model: "ZHIPU/GLM-5.1"
    provider_api: "openai_chat"
    client_protocol: "codex_responses"
    reasoning_mode: "thinking"          # GLM 只支持开/关思考

  # ── 视觉模型（支持图像输入）──
  # Qwen-VL / Qwen3-VL 等：支持图像输入，可用于图片问答。
  # 配置方式与纯文本模型完全一样，代理会自动把 Codex 发来的
  # 图片（image_url / input_image）透传给上游。
  moma_qwen_vl:
    base_url: "https://moma.cmecloud.cn/v1"
    api_key_env: "AGENT_BRIDGE_API_KEY"
    model: "Qwen/Qwen3-VL"               # MOMA 上的视觉模型 ID，按实际填写
    provider_api: "openai_chat"
    client_protocol: "codex_responses"
    reasoning_mode: "auto"

server:
  host: "0.0.0.0"
  port: 17681

logging:
  level: "INFO"
```

启动时选择 provider：

```bash
agent-bridge run -p moma_glm52        # 纯文本对话
agent-bridge run -p moma_qwen_vl      # 视觉模型（可读图）
```

> 完整字段说明见 `config.yaml.example`。

## 协议兼容矩阵

这里的"客户端"指本地 agent CLI，"上游 API 协议"指模型供应商实际暴露的接口协议。

| 客户端 | 上游 API 协议 | 状态 | 说明 |
|--------|---------------|------|------|
| Codex | OpenAI Chat Completions | 已实现，主稳定路径 | Codex 发 `/v1/responses`，AgentBridge 转为上游 `/v1/chat/completions`。 |
| Codex | OpenAI Responses | 默认兼容，未做代理转换 | 如果上游完整支持 OpenAI Responses，Codex 通常可直接连接；AgentBridge 暂未实现 `codex_responses -> openai_responses`。 |
| Codex | Anthropic Messages | 暂未实现 | 需要 `codex_responses -> anthropic_messages`。 |

当前真正由 AgentBridge 实现的核心转换：

```text
codex_responses -> openai_chat
anthropic -> openai_chat
```

## 端点

| 端点 | 说明 |
|------|------|
| `/v1/responses` | Codex Responses 兼容入口 |

| `/v1/chat/completions` | OpenAI Chat Completions 兼容入口 |
| `/v1/completions` | Legacy completions，自动转换到 chat |
| `/v1/models` | 当前默认模型 |
| `/health` | 健康检查 |
| `/logs` | 最近结构化请求日志 |
| `/dashboard` | 本地日志看板 |

## 推理强度调节

Codex 和部分客户端通过 `reasoning: {"effort": "minimal"|"low"|"medium"|"high"}`
控制模型回答前的思考程度。不同上游 provider 对这个参数的支持方式不同，AgentBridge
在代理层做转换，让调节在所有 provider 上都能生效。

### 工作方式

在 provider 配置里设置 `reasoning_mode`：

| reasoning_mode | 行为 | 适用 provider |
|----------------|------|---------------|
| `auto`（默认） | 仅对 OpenAI 官方 API (`api.openai.com`) 转发 `reasoning_effort`，其他 provider 不发送 | 所有 provider（推荐） |
| `passthrough` | 直接把 `reasoning_effort` 透传给上游（不管上游是否支持） | OpenAI 官方等标准 provider |
| `thinking` | effort 映射成 `thinking: {"type": "enabled"/"disabled"}` | 智谱 GLM / MOMA（只支持开/关，不支持强度梯度） |
| `none` | 不处理，不向上游发送任何 reasoning 字段 | 明确不需要调节的 provider |

> **注意**：`reasoning_effort` 是 OpenAI o 系列模型专属字段。MOMA、Kimi、DeepSeek、
> Qwen 等第三方 OpenAI 兼容 provider 不认识该字段，发送后可能返回 400 错误。
> 默认 `auto` 模式会自动检测上游是否为 OpenAI 官方 API，只有官方 API 才转发该字段，
> 因此 Kimi/Kimi-K3 等模型应使用 `auto`（或 `none`）模式。

`thinking` 模式的映射规则（探测确认 GLM 上游只支持开/关二态）：

| Codex effort | 映射结果 | 效果 |
|--------------|----------|------|
| `minimal` / `low` | `thinking: {"type": "disabled"}` | 关闭思考，响应快 |
| `medium` / `high` | `thinking: {"type": "enabled"}` | 开启思考，响应慢但更深入 |

### 配置

`config.yaml` 中给 provider 加 `reasoning_mode`：

```yaml
providers:
  moma_glm51:
    base_url: "https://moma.cmecloud.cn/v1"
    api_key_env: "AGENT_BRIDGE_API_KEY"
    model: "ZHIPU/GLM-5.1"
    provider_api: "openai_chat"
    client_protocol: "codex_responses"
    reasoning_mode: "thinking"
```

交互式或脚本式配置时也可以指定：

```bash
agent-bridge configure --reasoning-mode thinking
```

`agent-bridge serve --reasoning-mode thinking` 可临时覆盖。

### 用户侧怎么调

在 Codex profile（`~/.codex/agent_bridge.config.toml`）里设置：

```toml
model = "ZHIPU/GLM-5.1"
model_provider = "agent_bridge"
model_reasoning_effort = "high"   # minimal|low|medium|high
```

Codex 会把这个值放进请求的 `reasoning.effort` 字段发给 AgentBridge，AgentBridge 再
按 provider 的 `reasoning_mode` 转换后转发给上游。用户**不需要安装额外脚本**，只要
通过 `agent-bridge run` / `agent-bridge start` 启动（已有的正常流程），映射就自动生效。

## 内联图片压缩

Codex 发送图片时使用 `data:image/...;base64,...` 内联格式。高分辨率截图/照片编码后
可达数 MB，部分上游网关会因请求体过大返回 401/413 错误。

AgentBridge 在代理层自动对大图做降采样和重新编码，大幅减小请求体：

```yaml
image_compression:
  enabled: true        # 默认开启
  max_dim: 2048        # 最大宽/高像素，超过则等比缩小
  quality: 85          # JPEG 质量 (1-100)，带透明度的图片自动用 PNG
```

- 需要 Pillow（`pip install Pillow`），未安装时自动降级为不压缩。
- 小于 50KB 的图片不压缩。
- 压缩后若体积反而变大则保留原图。
- HTTP/HTTPS 图片 URL 不受影响（仅处理 base64 data URL）。

## 观测

查看最近请求日志：

```bash
curl http://127.0.0.1:17681/logs
curl http://127.0.0.1:17681/logs?limit=20
```

打开 dashboard：

```text
http://127.0.0.1:17681/dashboard
```

日志字段包括 request id、provider、model、endpoint、latency（秒）、status、stream state、error、token usage 来源、token 警告状态。

Dashboard 时间显示为 UTC+8（北京时间），latency 以秒为单位（保留两位小数），tokens 明确标注为输入 / 输出 / 总计。

### Token 用量观测

AgentBridge 会自动向所有 OpenAI Chat Completions 兼容的上游请求流式 token 用量
（通过标准 `stream_options.include_usage`），并在 `/logs` 和 dashboard 里展示。

工作方式（能测就显示，不兼容不报错）：

- 代理对每个上游流式请求附加 `stream_options.include_usage = true`。
- 上游若支持，会在流的最后一个 chunk 里返回 `usage`（`prompt_tokens` /
  `completion_tokens` / `total_tokens`）。代理解析后写入请求日志和响应体。
- 上游若不支持或忽略该字段，请求照常完成，日志里 `token_usage.source` 显示为
  `unavailable`，**不会报错、不影响内容**。
- 字段命名同时兼容 OpenAI 风格（`prompt_tokens`）和 Anthropic 风格
  （`input_tokens`）。

`/logs` 里每条请求的 `token_usage` 字段示例：

```json
{
  "source": "upstream",
  "input_tokens": 10,
  "output_tokens": 6,
  "total_tokens": 16
}
```

`source` 取值：

| source        | 含义 |
|---------------|------|
| `upstream`    | 上游真实返回了 usage |
| `unavailable` | 上游未返回 usage（代理未做本地估算） |

已知会返回 token 用量的上游（流式 `include_usage`）：

| 上游 / 模型 | 是否返回 usage | 备注 |
|-------------|----------------|------|
| OpenAI 官方（gpt-4o / gpt-5 等） | 是 | 标准 `stream_options.include_usage` |
| 智谱 GLM（MOMA `moma.cmecloud.cn`，GLM-4.x / 5.x） | 视上游版本而定 | 以实际 `/logs` 里 `source` 为准 |
| 其他 OpenAI 兼容 provider | 视实现而定 | 不支持的自动降级为 `unavailable` |

如果你接入的上游确实返回了 usage，但在 `/logs` 里仍显示 `unavailable`，说明该
上游没有遵循 OpenAI 的 `include_usage` 约定。这不影响请求本身，只是 token 量
无法观测。

### Token 用量过大提醒

AgentBridge 支持对输入 token 用量进行过大提醒，防止请求超出模型的上下文窗口限制。

配置方式（`config.yaml`）：

```yaml
# 全局默认：输入 token 上限，0 = 不检查
max_input_tokens: 130000
# 达到上限的多少比例时发出"接近上限"警告（默认 0.85 = 85%）
token_warning_ratio: 0.85
```

也可以在 provider 级别单独设置：

```yaml
providers:
  moma_glm51:
    # ...其他配置...
    max_input_tokens: 130000
```

警告级别：

| 级别 | 含义 | Dashboard 显示 | 注入 Codex 终端 |
|------|------|---------------|---------------|
| `ok` | 输入 token 未达到警告阈值 | 绿色 `ok` | 否 |
| `approaching` | 输入 token 达到 `ratio × max` | 黄色 `approaching` | 是 |
| `exceeded` | 输入 token 达到或超过 `max` | 红色 `exceeded` | 是 |
| `disabled` | 未配置 `max_input_tokens` 或上游未返回 usage | 灰色 `off` | 否 |

当警告级别为 `approaching` 或 `exceeded` 时，AgentBridge 会自动在 Codex 终端的响应内容末尾注入一段警告文本，用户无需打开 dashboard 即可看到：

```text
你的正常回复内容...

---
⚠️ AgentBridge 提醒：输入 token 已达 110500（上限 130000 的 85%），接近模型输入限制，请注意控制上下文长度。
```

> **关于 1024k token：** `1024k` = 1,024,000 tokens（约 1M），按英文 ~4 字符/token 约等于 400 万字符，中文约 50-100 万中文字符。

## 常见问题

### PowerShell 禁止运行 npm/codex.ps1

用 `.cmd`：

```powershell
npm.cmd --version
codex.cmd --version
```

或放开当前用户策略：

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

### Codex 找不到模型 metadata

Codex 可能输出：

```text
Model metadata for `ZHIPU/GLM-5.1` not found. Defaulting to fallback metadata.
```

这是 Codex 本地没有该非 OpenAI 官方模型的 metadata，不代表 AgentBridge、URL 或 API key 配置错误。只要请求能正常返回内容，通常可以忽略。

### 上游 401: No Bearer Authentication information found

说明 AgentBridge 没读到 provider key。检查：

```bash
python -c "from agent_bridge.config import Config; c=Config.from_file('config.yaml'); p=c.get_provider(); print(c.active_provider, len(p.api_key or ''), p.base_url, p.model)"
```

key 长度为 0 时，检查 `api_key` / `api_key_env`：

```yaml
api_key: your-real-key
```

或：

```yaml
api_key_env: API_KEY
```

并确保环境变量存在。

### -p 切换 provider 后 model 没变

确保 `config.yaml` 中对应 provider 配置了正确的 `model` 字段。`agent-bridge run -p <provider>` 会自动将 provider 的 model 同步到 Codex profile，不需要手动编辑 `~/.codex/agent_bridge.config.toml`。

### 端口被旧代理占用

Windows：

```powershell
netstat -ano | findstr :17681
taskkill /PID <pid> /F
```

Linux：

```bash
lsof -i :17681
kill <pid>
```

## 开发

```bash
pytest tests -v
black src tests
isort src tests
mypy src
```

主包名是 `agent_bridge`。`moma_proxy` 仅作为迁移期兼容 wrapper 保留。
