"""Double-click desktop entry point. Tk owns the main thread, aiohttp owns a worker."""

from __future__ import annotations

import asyncio
import json
import os
import queue
import secrets
import sys
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import messagebox, ttk
from typing import Protocol, cast

from aiohttp import web

from .desktop_ui import (
    ERROR,
    FONT,
    INK,
    MUTED,
    PAPER,
    TEAL,
    WHITE,
    ModelPopup,
    card,
    configure_icons,
    configure_styles,
    heading,
    label,
    step,
)
from .gateway import create_gateway
from .gateway_config import (
    DEFAULT_MODEL_ALIAS,
    OPENAI_BASE_URL,
    GatewayConfig,
    gateway_from_mapping,
    valid_identifier,
)
from .observability import APP_REQUEST_LOGS
from .providers.openai_chat import ModelListError, fetch_models

VAULT_ID = ("AgentBridge", "desktop-gateway")
PROVIDER_VAULT_ID = ("AgentBridge", "desktop-provider")


class Vault(Protocol):
    def get_password(self, service: str, account: str, /) -> str | None: ...
    def set_password(self, service: str, account: str, value: str, /) -> None: ...
    def delete_password(self, service: str, account: str, /) -> None: ...


def native_vault() -> Vault | None:
    """Only allow the two OS credential stores, never a plaintext fallback."""
    try:
        if sys.platform == "darwin":
            from keyring.backends.macOS import Keyring

            return cast(Vault, Keyring())
        if sys.platform == "win32":
            from keyring.backends.Windows import WinVaultKeyring

            return cast(Vault, WinVaultKeyring())
    except ImportError:
        pass
    return None


class GatewayService(threading.Thread):
    def __init__(self, config: GatewayConfig):
        super().__init__(name="AgentBridge", daemon=True)
        self.config = config
        self.updates: queue.SimpleQueue[str] = queue.SimpleQueue()
        self.shutdown = threading.Event()

    def run(self) -> None:
        try:
            asyncio.run(self._serve())
        except OSError:
            self.updates.put("端口不可用，请检查是否已经打开了 AgentBridge")
        except Exception:
            self.updates.put("网关启动失败，请检查网络与配置")
        finally:
            self.updates.put("stopped")

    async def _serve(self) -> None:
        app = create_gateway(self.config)
        runner = web.AppRunner(app, access_log=None, handler_cancellation=True, shutdown_timeout=2)
        await runner.setup()
        try:
            await web.TCPSite(runner, self.config.host, self.config.port).start()
            self.updates.put("running")
            last = None
            while not self.shutdown.is_set():
                await asyncio.sleep(0.2)
                logs = app[APP_REQUEST_LOGS].list(limit=1)
                if logs and logs[0]["request_id"] != last:
                    record = logs[0]
                    last = record["request_id"]
                    usage = record["token_usage"]
                    tokens = usage["total_tokens"]
                    summary = f"{tokens} tokens" if tokens is not None else "用量未知"
                    code = (
                        "流中断"
                        if record["stream_state"] == "error" and record["status"] == 200
                        else record["status"]
                    )
                    self.updates.put(
                        f"最近请求   {code}   ·   {record['latency_s']:.2f} s   ·   {summary}"
                    )
        finally:
            await runner.cleanup()


MODEL_HINT = "下拉选择或手填模型 ID"


def _load_models(config: GatewayConfig, results: queue.SimpleQueue[tuple[str, ...] | int]) -> None:
    """No Tk calls on a worker, even when the user closes the window mid-request."""
    try:
        results.put(asyncio.run(fetch_models(config)))
    except ModelListError as exc:
        results.put(exc.status)
    except Exception:
        results.put(0)


class GatewayWindow:
    def __init__(
        self, root: tk.Tk, *, vault: Vault | None, port: int = 17682, prefill_only: bool = False
    ):
        self.root = root
        self.port = port
        self.address = f"http://127.0.0.1:{port}"
        self.vault = vault
        # A launcher that owns the loopback key can opt into provider-only autofill.
        self._prefill_only = prefill_only
        self._vault_id = PROVIDER_VAULT_ID if prefill_only else VAULT_ID
        self.running = False
        self.closing = False
        self.service: GatewayService | None = None
        self._lookup: queue.SimpleQueue[tuple[str, ...] | int] | None = None
        self._lookup_timer: str | None = None
        self.status = tk.StringVar(root, "填写 API Key 后，可获取模型或手填模型 ID")
        self.metrics = tk.StringVar(root, "仅本机可访问   ·   关闭窗口将停止服务")
        self.model_hint = tk.StringVar(root, MODEL_HINT)
        stored = {}
        if vault is not None:
            try:
                stored = json.loads(vault.get_password(*self._vault_id) or "{}")
                if not isinstance(stored, dict) or not all(
                    isinstance(v, str) for v in stored.values()
                ):
                    stored = {}
            except Exception:
                self.status.set("无法读取系统凭据，可手动填入密钥")
        self.remember = tk.BooleanVar(root, bool(stored))
        self.has_saved = bool(stored)
        # Old vault records only contain "openai" and are always bound to OpenAI.
        self.custom = stored.get("provider") == "custom"
        if self.custom:
            api_key = stored.get("api_key", "")
            model = stored.get("model", "")
        else:
            api_key = os.environ.get("OPENAI_API_KEY") or stored.get("openai", "")
            model = os.environ.get("OPENAI_MODEL") or stored.get("model", "gpt-5")
        self.openai_key = tk.StringVar(root, api_key)
        self.base_url = tk.StringVar(
            root, stored.get("base_url", "") if self.custom else OPENAI_BASE_URL
        )
        self.gateway_key = tk.StringVar(
            root,
            os.environ.get("AGENT_BRIDGE_GATEWAY_KEY")
            or stored.get("gateway")
            or secrets.token_urlsafe(32),
        )
        self.model = tk.StringVar(root, model)
        self.proxy = tk.StringVar(root, stored.get("proxy", ""))
        self._build()
        self.base_url.trace_add("write", self._endpoint_changed)
        self.openai_key.trace_add("write", self._invalidate_models)
        self.proxy.trace_add("write", self._invalidate_models)
        if self.openai_key.get() and not prefill_only:
            self.toggle()

    def _build(self) -> None:
        root = self.root
        root.title("AgentBridge")
        root.resizable(True, False)
        root.protocol("WM_DELETE_WINDOW", self.close)
        if sys.platform == "darwin":
            root.createcommand("tk::mac::Quit", self.close)
        self._header_icon = configure_icons(root)
        configure_styles(root)
        root.configure(bg=PAPER)
        panel = tk.Frame(root, bg=PAPER, padx=26, pady=20)
        panel.pack(fill="both", expand=True)
        panel.columnconfigure((0, 1), weight=1, uniform="cards", minsize=426)
        self.badge = heading(panel, self._header_icon)
        self._settings(card(panel, 0))
        self._connection_steps(card(panel, 1))
        footer = tk.Frame(panel, bg=PAPER)
        footer.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(14, 0))
        self.detail = label(footer, size=13, color=MUTED, textvariable=self.status, width=1)
        self.detail.pack(side="left", expand=True, fill="x")
        label(footer, size=13, color=MUTED, textvariable=self.metrics).pack(side="right")
        self._set_locked(False)
        self.key_entry.focus_set()
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(), root.winfo_reqheight())

    def _settings(self, parent: tk.Frame) -> None:
        title = tk.Frame(parent, bg=WHITE)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        label(title, "模型服务", 19, INK, True).pack(side="left")
        self.custom_button = ttk.Button(
            title, text="自定义", width=8, command=lambda: self._select_provider(True)
        )
        self.custom_button.pack(side="right")
        self.openai_button = ttk.Button(
            title, text="OpenAI", width=8, command=lambda: self._select_provider(False)
        )
        self.openai_button.pack(side="right")

        def caption(row: int, name: str, hint: str = "") -> tk.Label:
            bar = tk.Frame(parent, bg=WHITE)
            bar.grid(row=row, column=0, sticky="ew", pady=(11, 5))
            label(bar, name, 14, INK, True).pack(side="left")
            detail = label(bar, hint, 12, MUTED)
            detail.pack(side="right")
            return detail

        def entry(row: int, variable: tk.StringVar, masked: bool = False) -> ttk.Entry:
            field = ttk.Entry(
                parent,
                textvariable=variable,
                show="•" if masked else "",
                font=(FONT, -15),
                width=20,
                exportselection=False,
            )
            field.grid(row=row, column=0, sticky="ew")
            return field

        self.url_hint = caption(1, "服务地址", "Base URL")
        self.url_entry = entry(2, self.base_url)
        caption(3, "API Key", "仅用于访问模型服务")
        self.key_entry = entry(4, self.openai_key, True)
        caption(5, "出站代理", "可选，留空读取环境变量")
        self.proxy_entry = entry(6, self.proxy)
        self.hint_label = caption(7, "对话模型")
        self.hint_label.configure(textvariable=self.model_hint)
        chooser = tk.Frame(parent, bg=WHITE)
        chooser.grid(row=8, column=0, sticky="ew")
        self.fetch_button = ttk.Button(
            chooser, text="获取模型", style="Secondary.TButton", command=self._discover, width=8
        )
        self.fetch_button.pack(side="right", fill="y", padx=(9, 0))
        self.model_box = ttk.Combobox(
            chooser,
            textvariable=self.model,
            width=16,
            height=9,
            font=(FONT, -15),
            exportselection=False,
        )
        self.model_box.pack(side="left", fill="x", expand=True)
        self.model_popup = ModelPopup(self.root, self.model_box)
        self.model_box.bind("<ButtonPress-1>", self._first_dropdown)
        self.model_box.bind("<Down>", self._first_dropdown)
        self.model_box.bind("<Alt-Down>", self._first_dropdown)
        parent.rowconfigure(9, weight=1)
        if self.vault is not None:
            self.save = ttk.Checkbutton(
                parent,
                text=(
                    "记住 API Key，下次自动填入"
                    if self._prefill_only
                    else "用系统凭据库记住设置和密钥，下次自动启动"
                ),
                variable=self.remember,
                command=self._remember_changed,
            )
            self.save.grid(row=9, column=0, sticky="w", pady=(16, 14))
        else:
            label(parent, "密钥仅在本次运行中使用", 13, MUTED).grid(
                row=9, column=0, sticky="w", pady=(16, 14)
            )
        self.action = ttk.Button(
            parent, text="启动网关", command=self.toggle, style="Start.TButton"
        )
        self.action.grid(row=10, column=0, sticky="ew")

    def _connection_steps(self, parent: tk.Frame) -> None:
        title = tk.Frame(parent, bg=WHITE)
        title.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        label(title, "连接 Claude Desktop", 19, INK, True).pack(side="left")
        ttk.Button(title, text="找不到入口？", style="Secondary.TButton", command=self._help).pack(
            side="right"
        )

        def note(row: int, text: str) -> None:
            label(parent, text, 14, MUTED).grid(row=row, column=0, sticky="w", padx=(33, 0), pady=1)

        def copy_row(
            row: int, name: str, value: str, button: str, command: Callable[[], None]
        ) -> None:
            label(parent, name, 13, MUTED).grid(
                row=row, column=0, sticky="w", padx=(33, 0), pady=(5, 3)
            )
            line = tk.Frame(parent, bg=PAPER)
            line.grid(row=row + 1, column=0, sticky="ew", padx=(33, 0), pady=(0, 5))
            label(line, value, 14, INK, True).pack(side="left", padx=11, pady=6)
            ttk.Button(line, text=button, style="Secondary.TButton", command=command).pack(
                side="right", fill="y"
            )

        step(parent, 1, 1, "选择第三方推理服务")
        note(2, "打开 Configure Third-Party Inference。")
        note(3, "选择 Gateway，认证方式选 Bearer。")
        step(parent, 4, 2, "填入本地网关信息")
        copy_row(5, "网关地址  ·  Base URL", self.address, "复制地址", self.copy_address)
        copy_row(7, "网关密钥  ·  API Key", "••••••••••••", "复制密钥", self.copy_key)
        note(9, "只粘贴这里的网关密钥，勿填左侧 API Key。")
        step(parent, 10, 3, "选择模型，应用设置")
        note(11, "先试自动发现，实际使用左侧选定的模型。")
        copy_row(
            12, "若需手填模型，请使用这个别名", DEFAULT_MODEL_ALIAS, "复制别名", self.copy_alias
        )

    def _help(self) -> None:
        messagebox.showinfo(
            "连接 Claude Desktop",
            "先启动网关，再到 Claude Desktop 查找 Configure Third-Party Inference。"
            "Mac 上可以试试在菜单栏「帮助」中搜索此名称。\n\n"
            "该功能取决于桌面端版本及组织策略。若找不到，请确认当前版本支持第三方推理，"
            "并检查管理员设置。不要把网关地址填到 MCP 连接器中。\n\n"
            "应用设置后，按提示重启桌面端，发送一条消息并查看网关底部的请求状态。\n\n"
            "此处用于 Claude Desktop。AgentBridge 不会启动 Claude Code 或改写客户端配置。",
            parent=self.root,
        )

    def _copy(self, value: str, confirmation: str) -> None:
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.status.set(confirmation)

    def copy_address(self) -> None:
        self._copy(self.address, "已复制网关地址，粘贴到 Base URL，末尾不用加 /v1")

    def copy_key(self) -> None:
        self._copy(self.gateway_key.get(), "已复制独立网关密钥，请粘贴到 Claude Desktop 的 API Key")

    def copy_alias(self) -> None:
        self._copy(DEFAULT_MODEL_ALIAS, "已复制模型别名，实际模型由 AgentBridge 选择")

    def _set_locked(self, locked: bool) -> None:
        self.model_popup.hide()
        state = "disabled" if locked else "normal"
        for field in (
            self.key_entry,
            self.model_box,
            self.proxy_entry,
            self.openai_button,
            self.custom_button,
            self.fetch_button,
        ):
            field.configure(state=state)
        self.url_entry.configure(state=state if self.custom else "readonly")
        self.url_hint.configure(
            text="OpenAI 兼容 Base URL，通常以 /v1 结尾" if self.custom else "OpenAI 官方 API"
        )
        self.openai_button.configure(style="Segment.TButton" if self.custom else "Selected.TButton")
        self.custom_button.configure(style="Selected.TButton" if self.custom else "Segment.TButton")

    def _select_provider(self, custom: bool) -> None:
        if self.custom == custom or self.service:
            return
        self.custom = custom
        self.base_url.set("" if custom else OPENAI_BASE_URL)
        if not custom:
            self.model.set(os.environ.get("OPENAI_MODEL") or "gpt-5")
            self.openai_key.set(os.environ.get("OPENAI_API_KEY", ""))
        self._set_locked(False)
        (self.url_entry if custom else self.key_entry).focus_set()
        self.status.set(
            "请输入可信服务商的 Base URL 和对应的 API Key"
            if custom
            else "使用 OpenAI 官方接口，请填写 OpenAI API Key"
        )

    def _endpoint_changed(self, *_args: str) -> None:
        # Never send the previous provider's credential to a newly edited URL.
        self.openai_key.set("")
        self.model.set("")
        if self._prefill_only:
            self.remember.set(False)
            self.has_saved = False

    def _invalidate_models(self, *_args: str) -> None:
        self._cancel_lookup()
        self.model_popup.hide()
        self.model_box.configure(values=())
        self.fetch_button.configure(text="获取模型", state="normal")
        self.model_hint.set(MODEL_HINT)
        self.hint_label.configure(fg=MUTED)

    def _cancel_lookup(self) -> None:
        if self._lookup_timer is not None:
            self.root.after_cancel(self._lookup_timer)
            self._lookup_timer = None
        self._lookup = None

    def _first_dropdown(self, event: tk.Event[ttk.Combobox]) -> str | None:
        if event.type == tk.EventType.ButtonPress and "arrow" not in self.model_box.identify(
            event.x, event.y
        ):
            return None
        if self.service or self.model_popup.winfo_ismapped():
            self.model_popup.hide()
        elif self.model_box["values"]:
            self.model_popup.show()
        else:
            self.model_box.focus_set()
            self._discover()
        return "break"

    def _discover(self) -> None:
        if self._lookup is not None or self.service:
            return
        config = self._configuration(discovery=True)
        if config is None:
            return
        self.model_hint.set("正在获取模型…")
        self.hint_label.configure(fg=MUTED)
        self.model_box.focus_set()
        self.fetch_button.configure(text="获取中…", state="disabled")
        self._lookup = queue.SimpleQueue()
        threading.Thread(target=_load_models, args=(config, self._lookup), daemon=True).start()
        self._poll_models()

    def _poll_models(self) -> None:
        self._lookup_timer = None
        if self._lookup is None:
            return
        try:
            result = self._lookup.get_nowait()
        except queue.Empty:
            self._lookup_timer = self.root.after(60, self._poll_models)
            return
        self._lookup = None
        self.fetch_button.configure(state="normal", text="重新获取")
        if isinstance(result, int):
            self.hint_label.configure(fg=ERROR)
            self.model_hint.set("获取失败，可手填 ID")
            self.status.set(
                {
                    401: "API Key 无效，请检查当前服务商的密钥",
                    403: "没有访问模型列表的权限，可手填模型 ID",
                    404: "服务商未提供模型列表，请检查 Base URL 或手填模型 ID",
                    429: "获取次数过多，请稍后重试或手填模型 ID",
                    502: "无法连接服务商，请检查网络、代理和服务地址",
                    504: "获取模型超时，请检查网络和代理",
                }.get(result, "无法读取服务商的模型列表，请手填模型 ID")
            )
            return
        self.model_box.configure(values=result)
        if not result:
            self.model_hint.set("未找到候选，可手填 ID")
            self.status.set("模型列表为空或没有可识别的对话模型")
            return
        self.fetch_button.configure(text="刷新列表")
        self.model_hint.set(f"{len(result)} 个候选模型，可手填 ID")
        self.status.set(
            "请选择支持 Chat Completions 的模型"
            if self.custom
            else "GPT-6 系列自动使用 Responses API"
        )
        if not self.model.get().strip() and len(result) == 1:
            self.model_box.current(0)
        if self.root.focus_get() == self.model_box and self.root.state() == "normal":
            self.model_popup.show()

    def _remember_changed(self) -> None:
        if not self.remember.get():
            self.forget()
        elif self.running:
            self._save()
        elif self._prefill_only:
            if not self.openai_key.get().strip():
                self.status.set("填写 API Key 后，启动网关时会记住密钥")
            elif self._configuration(discovery=True) is not None:
                self._save()
            else:
                self.remember.set(False)

    def _save(self) -> None:
        if not self.remember.get() or self.vault is None:
            return
        record = {
            "provider": "custom" if self.custom else "openai",
            "base_url": self.base_url.get().strip(),
            "api_key" if self.custom else "openai": self.openai_key.get().strip(),
            "model": self.model.get().strip(),
        }
        if not self._prefill_only:
            record.update(gateway=self.gateway_key.get(), proxy=self.proxy.get().strip())
        value = json.dumps(record)
        try:
            if self.vault.get_password(*self._vault_id) != value:
                self.vault.set_password(*self._vault_id, value)
            self.has_saved = True
            if not self.running:
                self.status.set("已记住当前服务的 API Key，下次打开自动填入")
        except Exception:
            self.remember.set(False)
            self.status.set("系统凭据保存失败，请检查凭据库权限")

    def forget(self) -> None:
        self.remember.set(False)
        if self.has_saved and self.vault is not None:
            try:
                self.vault.delete_password(*self._vault_id)
                self.has_saved = False
                self.status.set("已从系统凭据库移除，本次运行不受影响")
            except Exception:
                self.remember.set(True)
                self.status.set("系统凭据删除失败，请检查凭据库权限")

    def _configuration(self, *, discovery: bool = False) -> GatewayConfig | None:
        url = self.base_url.get().strip().rstrip("/") if self.custom else OPENAI_BASE_URL
        key = self.openai_key.get().strip()
        model = self.model.get().strip()
        proxy = self.proxy.get().strip()
        if not url or url.endswith(("/models", "/chat/completions", "/responses")):
            self.status.set("请填写服务商的 Base URL，去掉末尾的 /models 或 /chat/completions")
            return None
        if not key:
            self.status.set("请先填写当前服务商的 API Key")
            self.key_entry.focus_set()
            return None
        if "@" in proxy:
            self.status.set("含认证信息的代理请使用 HTTPS_PROXY 环境变量")
            return None
        if not discovery and not valid_identifier(model):
            self.status.set("请选择对话模型，或输入有效的模型 ID")
            self.model_box.focus_set()
            return None
        name = "custom" if self.custom else "openai_gpt"
        legacy = self.custom and not model.startswith(("gpt-", "o1", "o3", "o4"))
        try:
            return gateway_from_mapping(
                {
                    "gateway": {"provider": name, "port": self.port},
                    "providers": {
                        name: {
                            "base_url": url,
                            # Discovery must also work when no model has been selected yet.
                            "model": DEFAULT_MODEL_ALIAS if discovery else model,
                            "max_tokens_field": "max_tokens" if legacy else "max_completion_tokens",
                            "proxy": {"url": proxy or None},
                        }
                    },
                },
                credentials={
                    "OPENAI_API_KEY": key,
                    "AGENT_BRIDGE_GATEWAY_KEY": self.gateway_key.get(),
                },
            )
        except ValueError:
            self.status.set("请检查密钥、代理和服务地址，非本机服务必须使用 HTTPS")
            return None

    def toggle(self) -> None:
        if self.service is not None:
            self.service.shutdown.set()
            self.action.configure(state="disabled")
            self.status.set("正在停止网关…")
            return
        config = self._configuration()
        if config is None:
            return
        self._cancel_lookup()
        self._set_locked(True)
        self.model_hint.set("停止网关后可更换模型")
        self.hint_label.configure(fg=MUTED)
        self.fetch_button.configure(text="获取模型")
        self.status.set("正在启动本地网关…")
        self.action.configure(state="disabled")
        self.service = GatewayService(config)
        self.service.start()
        self.root.after(60, self._poll)

    def _poll(self) -> None:
        service = self.service
        if service is None:
            return
        while not service.updates.empty():
            state = service.updates.get()
            if state == "running":
                self.running = True
                self.badge.configure(text="●   运行中", fg=TEAL)
                path = "已配置代理" if service.config.proxy else "直连"
                protocol = service.config.api_for(self.model.get().strip())
                api = "Responses" if protocol == "openai_responses" else "Chat Completions"
                self.status.set(f"已启动  ·  {path}  ·  {self.model.get()}  ·  {api}")
                self.action.configure(text="停止网关", state="normal", style="Stop.TButton")
                self._save()
            elif state == "stopped":
                if self.running:
                    self.status.set("服务已停止，可以修改设置后再次启动")
                self.running = False
                self.service = None
                if self.closing:
                    self.root.destroy()
                    return
                self.badge.configure(text="●   已停止", fg=MUTED)
                self.action.configure(text="启动网关", state="normal", style="Start.TButton")
                self._set_locked(False)
                self.model_hint.set(MODEL_HINT)
                if self.model_box["values"]:
                    self.fetch_button.configure(text="刷新列表")
                return
            elif state.startswith("最近请求"):
                self.metrics.set(state)
            else:
                self.status.set(state)
        self.root.after(100, self._poll)

    def close(self) -> None:
        self._cancel_lookup()
        if self.service is None:
            self.root.destroy()
        else:
            self.closing = True
            self.toggle()


def main(*, prefill_only: bool = False) -> None:
    root = tk.Tk(className="AgentBridge")
    GatewayWindow(root, vault=native_vault(), prefill_only=prefill_only)
    root.mainloop()


if __name__ == "__main__":
    main()
