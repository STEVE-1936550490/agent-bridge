# AgentBridge

AgentBridge 提供两个相互独立的本地服务。桌面版双击启动 Anthropic Messages 网关，原有 Codex 代理继续使用独立的端口和配置。

```text
Claude Desktop  →  AgentBridge :17682 /v1/messages   →  OpenAI Responses / Chat Completions
Codex           →  AgentBridge :17681 /v1/responses  →  OpenAI 兼容供应商
```

## 桌面版快速开始

从 [GitHub Releases](https://github.com/STEVE-1936550490/agent-bridge/releases) 选择对应平台的 `AgentBridge-*.zip`，无需另装 Python。桌面预览版尚未签名或公证，系统可能提示或阻止打开。

1. **解压并双击**。Apple 芯片 Mac 选 `macOS-arm64`，Intel Mac 选 `macOS-x86_64`，打开 `AgentBridge.app`。Windows x64 解压整个文件夹，双击 `AgentBridge.exe`，保留旁边的 `runtime` 文件夹。
2. 在左侧选 **OpenAI** 或 **自定义**。OpenAI 使用官方地址。自定义可接入提供 OpenAI Chat Completions 兼容接口的服务，包括部分 DeepSeek、Qwen、GLM 和本地模型服务。先填服务商提供的 Base URL，再填该服务的 API Key。
3. 若需要出站代理，填入 `http://<代理主机>:<端口>`。留空会读取代理环境变量。从 Finder 启动的应用通常不会继承终端启动文件里的变量。
4. 点击 **获取模型** 或模型框的下拉箭头。可拖动列表右侧的滑块、滚动，或用方向键选择并按回车确认。按 Esc 取消。也可以手填完整模型 ID。选择 **OpenAI** 并填入 `gpt-6.3-astra` 后点击 **启动网关**，窗口左下角应显示 `Responses`。
5. 可选勾选「用系统凭据库记住设置和密钥，下次自动启动」。macOS 使用钥匙串，Windows 使用凭据管理器，仅保存最近使用的一套设置。此选项默认关闭，取消勾选会移除已保存的凭据。未保存时，重新打开会生成新的网关密钥，需要同步更新 Claude Desktop。

如果启动器单独管理本机网关密钥，可调用 `agent_bridge.desktop.main(prefill_only=True)`。此时左侧显示「记住 API Key，下次自动填入」。填好密钥后勾选，系统凭据库会单独记录最近一次勾选的服务、地址、模型和 API Key。重新打开后需手动启动网关。切换服务或修改地址会清空输入框并取消勾选，原记录会保留到下次保存。要删除记录，请在原服务下取消勾选。这个操作不会改动右侧网关密钥。

![AgentBridge 自定义服务和模型选择窗口，使用模拟模型列表](docs/images/desktop.png)

### 连接 Claude Desktop

在支持第三方推理的 Claude Desktop 中打开 **Configure Third-Party Inference**，选择 **Gateway** 和 **Bearer** 认证。使用 AgentBridge 右侧的复制按钮填表。应用更改，如界面要求请重启 Claude Desktop。发一条简短消息，检查 AgentBridge 底部的请求状态、耗时和用量。

| Claude Desktop 设置 | 值 |
|---|---|
| Gateway base URL | `http://127.0.0.1:17682`，末尾不加 `/v1` |
| Gateway API key | 点击右侧「复制密钥」获得。左侧的服务商 API Key 不填入 Claude Desktop |
| Model | 先试自动发现，若需手填则点击「复制别名」获得 `claude-sonnet-4-6`。实际推理使用左侧选定的模型 |

窗口显示「运行中」表示本地端口已就绪。最小化可保持服务运行，关闭窗口会停止服务。更换服务、模型或代理时，先停止网关再重新启动。保持网关密钥不变即可沿用 Claude Desktop 的设置。

找不到入口时，Mac 可尝试在菜单栏「帮助」中搜索上述英文名称。部分桌面版本或组织策略会限制第三方推理或模型 ID。该入口与 MCP 连接器和终端版 Claude Code 分开。AgentBridge 不会安装、启动 Claude Code CLI 或改写客户端配置。

### GPT-6 Astra 与上游接口

[OpenAI 的模型兼容性说明](https://developers.openai.com/api/docs/guides/deployment-checklist)要求 GPT-6.3 Astra 通过 Responses API 调用函数工具。网关按实际模型 ID 选路，无需修改客户端的地址或更换网关密钥。更改型号前先停止网关，改好再启动。

| 使用方式 | 上游请求 |
|---|---|
| 桌面版 OpenAI，GPT-6 系列（含 Astra） | `POST /v1/responses` |
| 桌面版 OpenAI，GPT-5.4 等其他型号 | `POST /v1/chat/completions` |
| 桌面版自定义服务 | 继续使用 Chat Completions |
| 服务器配置 | 省略 `provider_api` 时按上表自动选择，也可显式指定 `openai_responses` 或 `openai_chat` |

Responses 请求使用 `store: false`，由客户端随每轮请求提供历史记录。网关不会自动切换服务商、重复提交失败请求或在服务器端关联先前的响应。需要调用工具时，客户端负责执行工具并传回结果。客户端读到的本地记忆会随上下文发送给所选服务商。模型是否写入、修改或使用记忆，取决于客户端设置和模型行为。

### 模型列表与自定义服务

- 自定义地址填到 API 根路径，例如 `https://<服务商域名>/v1`，可按服务商文档使用其他路径。不要附加 `/models`、`/chat/completions` 或 `/responses`。仅本机回环地址允许 HTTP，其他地址要求 HTTPS。服务商会收到对应的 API Key、对话、图片和工具结果，请使用可信的地址。
- 获取模型会用当前凭据和代理向上游发一次 `GET <Base URL>/models`，读取 `data[].id`，不会发送对话或逐个试用模型。结果只在窗口内缓存。再次下拉复用列表，点击「刷新列表」重查。更改地址、密钥或代理会清空列表。切换到自定义或修改服务地址时会清除原有密钥，OpenAI 环境变量不会自动用于自定义服务。
- 列表只代表服务商返回的候选 ID。会过滤常见的嵌入、转录、图片等专用模型，但上游可能不标明支持哪些接口。没有列表权限、服务不提供此接口或找不到目标时，可直接手填模型 ID。仅支持原生 Anthropic Messages 的上游无法使用此模式。工具调用、流式用量和图片还需要所选模型及服务商支持。
- 网关自己的 `GET /v1/models` 只发布本地别名及选定模型的显示名。桌面版固定监听本机，直接使用窗口设置和进程环境变量，不自动读取当前目录的 YAML。

## 服务器与高级配置

已安装 Python 包的机器可直接运行 `agent-bridge gw`，等同于 `agent-bridge gateway`。不需要 Codex、图形界面或 YAML。启动前通过运行环境或密钥管理器注入两个不同的值。

| 环境变量 | 用途 |
|---|---|
| `OPENAI_API_KEY` | 上游 OpenAI 凭据 |
| `AGENT_BRIDGE_GATEWAY_KEY` | 客户端访问本地网关的高强度随机密钥 |
| `OPENAI_MODEL` | 可选，未指定模型时默认为 `gpt-5` |
| `HTTPS_PROXY` / `HTTP_PROXY` | 可选，支持小写名称和 `NO_PROXY` |

命令行可通过 `agent-bridge gw -c /path/to/config.yaml` 指定文件。优先级为 `-c`、`AGENT_BRIDGE_CONFIG`、项目原有的配置发现路径。请只从可信目录启动。缺少配置文件或只有旧 Codex 配置时使用内置 OpenAI 设置。显式指定的文件必须存在。服务端可单独使用下列配置，也可把 `gateway` 和新 provider 合入现有文件，原 `active_provider` 和 `server` 保持不变。

```yaml
gateway:
  host: "127.0.0.1"
  port: 17682
  api_key_env: AGENT_BRIDGE_GATEWAY_KEY
  provider: openai_gpt
  # 可选。指定时仅允许这些别名及其对应的真实模型 ID。
  models:
    claude-sonnet-4-6: gpt-6.3-astra
    claude-haiku-4-5: gpt-4.1-mini
providers:
  openai_gpt:
    base_url: "https://api.openai.com/v1"
    api_key_env: OPENAI_API_KEY
    # 省略时按模型选择接口。固定使用 Responses 时可取消下一行的注释。
    # provider_api: openai_responses
    model: gpt-6.3-astra
    proxy:
      use_env: true
      url: null
```

省略 `gateway.models` 时，默认把 `claude-sonnet-4-6` 映射到 provider 的 `model`，也接受这个模型 ID。服务器使用自定义服务时，将 `gateway.provider` 指向单独的供应商，按需选择 `openai_chat` 或 `openai_responses`，设置其 `base_url`、`api_key_env` 和 `model`。若 Chat Completions 服务使用旧版输出上限字段，设置 `max_tokens_field: max_tokens`。共享同一文件的 Codex 服务仍按原来的 `active_provider` 或 `-p` 工作。

### 出站代理与 SSH

网关给每个上游请求显式传入 aiohttp 的 `proxy`，启动时解析一次。修改后重启生效。

1. `proxy.url` 优先，填写 `http://<host>:<port>`。显式代理优先于 `NO_PROXY`。
2. 否则 `use_env: true` 时遵循 `NO_PROXY`。HTTPS 目标优先使用 `HTTPS_PROXY`，缺失时回退到 `HTTP_PROXY`。HTTP 目标使用 `HTTP_PROXY`。
3. 没有适用的代理时直接连接。`use_env: false` 且 `url: null` 可显式禁用代理。代理不可达时返回错误，禁止自动改走直连。HTTP 代理可通过 CONNECT 转发 HTTPS 请求，保留上游 TLS 验证。含认证信息的代理请使用环境变量。

Linux 服务器使用 SSH 反向转发时，在有 HTTP 代理的电脑上建立通道。以下命令使用占位符，请替换后执行。

```sh
ssh -NT -o ExitOnForwardFailure=yes -R 127.0.0.1:<服务器代理端口>:127.0.0.1:<本机HTTP代理端口> <用户>@<服务器>
```

服务器进程的 `HTTPS_PROXY` 指向 `http://127.0.0.1:<服务器代理端口>`。SSH 只转发端口，另一端需要已有的 HTTP 代理。若 Claude Desktop 和网关分处两台机器，可另用 `ssh -NT -L 17682:127.0.0.1:17682 <用户>@<服务器>` 将 Linux 网关接回桌面本机。两种隧道方向不同，均无需将网关暴露到公网。

### Anthropic 网关接口

除 `/health` 外均要求 `x-api-key` 或 `Authorization: Bearer …`。支持 `anthropic-version` 的 `2023-06-01` 和 `2026-10-21`，也可省略。请求体上限 32 MiB。

| 接口 | 行为 |
|---|---|
| `POST /v1/messages` | 非流式 Message 或 Anthropic SSE，支持系统指令、完整历史、图片和客户端工具 |
| `GET /v1/models` | Anthropic 格式的本地模型映射，支持 `limit`、`after_id`、`before_id` |
| `POST /v1/messages/count_tokens` | 本地粗估，响应头 `X-Token-Count-Source: estimated`。按请求 UTF-8 字节数除以 4，每幅图另计 1000，不用于计费 |
| `GET /logs` | 最近 100 条 API 请求的上游接口、模型、耗时、状态和用量，不含消息正文 |
| `GET /health` | 本地存活检查，不会调用 OpenAI |

**转换范围**

- 支持自定义函数工具、`tool_choice`、并行调用、`tool_use`、`tool_result` 和 `is_error`。网关只转换协议，工具由客户端执行。结果缺失或 ID 不匹配时返回 400。OpenAI 的 tool 消息只接受文本，因此工具结果中的图片会跟随所有工具结果，放入标有调用 ID 的 user 消息。
- 图片支持 base64 和 HTTP(S) URL，需选择支持视觉的模型。网关直接转换为 `image_url`。Anthropic 托管工具、文档块、缓存控制和扩展思考没有等价映射。未支持的工具及内容块会报错，缓存和思考设置不会透传。
- Responses 使用 `max_output_tokens`，将小于 16 的请求预算提升至 16。自定义停止序列会被拒绝。函数调用以 `call_id` 对应 `function_call_output`。文本增量会实时转发，工具参数等到上游完成后再统一校验和发出。流中断、拒绝或达到输出上限时，丢弃未完成的工具调用。用量取自终止事件。只转换客户端可见的内容，不转发推理摘要。
- 桌面工具搜索结果中的 `tool_reference` 会转换为工具名。OpenAI 官方 GPT-5/6 的非流式、无工具、单 token 连接检查在 Chat Completions 路径上也会使用 16 个输出 token 的预算。检查会实际访问上游并可能计费。
- Chat Completions 路径默认将 `max_tokens` 映射为 `max_completion_tokens`，其中可能包含推理 Token。桌面自定义服务对以 `gpt-`、`o1`、`o3`、`o4` 开头的模型沿用该字段，其他模型用 `max_tokens`。对 GPT-5、GPT-6 和 o 系列推理模型，系统指令进入 developer 角色，省略采样参数并拒绝自定义停止序列。其他模型最多转发四个停止序列。OpenAI 通常不返回命中的序列，`stop` 按 `end_turn` 处理。
- `length`、`tool_calls`、`content_filter` 分别映射为 `max_tokens`、`tool_use`、`refusal`。收到 `max_tokens` 时不应执行截断的工具调用。流式工具按索引独立拼接，先输出一个工具块，其余并行工具块按顺序结束。
- Chat Completions 流式请求通过 `stream_options.include_usage` 获取最终用量，在 `message_delta` 更新累计值。缺失时日志标注 `unavailable`，回复中数字占位为 0。网关不会向回复注入 Token 告警。上游认证和连接错误返回脱敏的 502，限流返回 429，已经开始的流通过 SSE `error` 报错。

### 构建桌面包

开发者安装 Python 3.11+ 和近期版本的 uv 后，在仓库根目录执行 `python scripts/build_desktop.py`，或用 `--target macOS-arm64`、`--target macOS-x86_64`、`--target Windows-x64` 选择单个平台。产物在 `dist/`，包含对应的独立 Python、Tk、证书和系统凭据库适配器。构建脚本没有开发者签名或公证步骤，系统可能提示无法验证发布者。源码运行桌面窗口需 Python 含 Tk，安装 `pip install -e ".[desktop]"` 后可使用 `agent-bridge-desktop`。

---

## Codex 代理

原有 Codex 代理支持 GLM 等 OpenAI Chat Completions 兼容 provider，会处理流中的 `reasoning_content` / `content` 分离并输出 Codex Responses stream。以下配置和端点均属于 Codex 服务，独立网关的认证和代理设置只作用于上面的网关端口。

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

## Codex 快速开始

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

将实际凭据放在环境变量中。`config.yaml` 已被 `.gitignore` 忽略。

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
  host: "127.0.0.1"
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

## Codex 代理端点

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

> **注意**：部分 OpenAI 推理模型支持 `reasoning_effort`。MOMA、Kimi、DeepSeek、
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

key 长度为 0 时，检查 `api_key_env` 指向的环境变量名。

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
