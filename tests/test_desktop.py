"""Desktop integration tests use real Tk controls and a real loopback listener."""

import http.client
import importlib.util
import json
import secrets
import socket
import time

import pytest


@pytest.fixture
def root(monkeypatch):
    tk = pytest.importorskip("tkinter")
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("OPENAI_MODEL", raising=False)
    monkeypatch.delenv("AGENT_BRIDGE_GATEWAY_KEY", raising=False)
    monkeypatch.delenv("HTTPS_PROXY", raising=False)
    monkeypatch.delenv("HTTP_PROXY", raising=False)
    # Isolate test-only gateway tokens from the user's system pasteboard.
    clipboard = []
    monkeypatch.setattr(tk.Misc, "clipboard_clear", lambda self: clipboard.clear())
    monkeypatch.setattr(tk.Misc, "clipboard_append", lambda self, text: clipboard.append(text))
    monkeypatch.setattr(tk.Misc, "clipboard_get", lambda self: "".join(clipboard))
    try:
        window = tk.Tk()
    except tk.TclError:
        pytest.skip("Tk display unavailable")
    yield window
    if window.tk.call("info", "commands", "."):
        window.destroy()


def wait(root, condition):
    deadline = time.monotonic() + 4
    while not condition():
        root.update()
        if time.monotonic() > deadline:
            pytest.fail("Window did not reach the requested gateway state")
        time.sleep(0.01)


def test_desktop_loads_both_icons_outside_the_project(root, tmp_path, monkeypatch):
    from agent_bridge.desktop import GatewayWindow

    root.withdraw()
    monkeypatch.chdir(tmp_path)
    icons = []
    iconphoto = root.iconphoto

    def set_icon(default, image):
        icons.append((default, image.width(), image.height()))
        iconphoto(default, image)

    monkeypatch.setattr(root, "iconphoto", set_icon)
    window = GatewayWindow(root, vault=None)
    assert icons == [(True, 512, 512)]
    logo = window._header_icon
    assert (logo.width(), logo.height()) == (42, 42)
    assert root.tk.call("image", "inuse", str(logo))


def test_double_click_start_stop_and_restart_without_configuration(
    root, unused_tcp_port, tmp_path, monkeypatch
):
    assert importlib.util.find_spec("agent_bridge.desktop")
    from agent_bridge.desktop import GatewayWindow

    monkeypatch.chdir(tmp_path)
    window = GatewayWindow(root, port=unused_tcp_port, vault=None)
    assert window.service is None
    key = window.gateway_key.get()
    assert len(key) >= 32
    secret = secrets.token_hex()
    window.openai_key.set(secret)
    window.model.set("gpt-4.1")
    window.toggle()
    wait(root, lambda: window.running)
    assert not list(tmp_path.iterdir())
    window.copy_address()
    assert root.clipboard_get() == f"http://127.0.0.1:{unused_tcp_port}"
    window.copy_key()
    assert root.clipboard_get() == key
    client = http.client.HTTPConnection("127.0.0.1", unused_tcp_port, timeout=2)
    client.request("GET", "/v1/models", headers={"Authorization": f"Bearer {key}"})
    reply = client.getresponse()
    assert reply.status == 200
    assert "gpt-4.1" in json.load(reply)["data"][0]["display_name"]
    client.close()
    window.toggle()
    wait(root, lambda: window.service is None)
    with pytest.raises(OSError):
        socket.create_connection(("127.0.0.1", unused_tcp_port), timeout=1)
    window.toggle()
    wait(root, lambda: window.running)
    service = window.service
    window.close()
    wait(root, lambda: not service.is_alive())


class MemoryVault:
    def __init__(self):
        self.password = None

    def get_password(self, service, account):
        return self.password

    def set_password(self, service, account, value):
        self.password = value

    def delete_password(self, service, account):
        self.password = None


@pytest.mark.parametrize("custom", [False, True])
def test_remember_api_key_only_after_opt_in(root, tmp_path, monkeypatch, custom):
    from agent_bridge.desktop import VAULT_ID, GatewayWindow

    root.withdraw()
    monkeypatch.chdir(tmp_path)
    gateway_key = secrets.token_hex()
    monkeypatch.setenv("AGENT_BRIDGE_GATEWAY_KEY", gateway_key)
    vault = MemoryVault()
    first = GatewayWindow(root, vault=vault, prefill_only=True)
    if custom:
        first.custom_button.invoke()
        first.base_url.set("https://provider.example/v1")
    key = secrets.token_hex()
    first.openai_key.set(key)
    first.model.set("model-1")
    first.proxy.set("http://127.0.0.1:8080")
    first._save()
    assert not first.remember.get() and vault.password is None
    assert first._vault_id != VAULT_ID
    first.save.invoke()
    saved = json.loads(vault.password)
    assert saved["api_key" if custom else "openai"] == key
    assert "gateway" not in saved and "proxy" not in saved
    assert gateway_key not in vault.password and not list(tmp_path.iterdir())
    for child in root.winfo_children():
        child.destroy()

    second = GatewayWindow(root, vault=vault, prefill_only=True)
    assert second.service is None and second.remember.get()
    assert second.custom == custom and second.base_url.get() == first.base_url.get()
    assert second.openai_key.get() == key and second.gateway_key.get() == gateway_key
    second.save.invoke()
    assert vault.password is None and second.openai_key.get() == key
    second.save.invoke()
    previous = vault.password
    if custom:
        second.base_url.set("https://other.example/v1")
    else:
        second.custom_button.invoke()
    assert not second.openai_key.get() and not second.remember.get()
    second.openai_key.set(secrets.token_hex())
    second._save()
    assert vault.password == previous


def test_opt_in_vault_can_restart_automatically_and_forget(root, unused_tcp_port, monkeypatch):
    from agent_bridge.desktop import GatewayWindow

    vault = MemoryVault()
    window = GatewayWindow(root, port=unused_tcp_port, vault=vault)
    assert vault.password is None and not window.remember.get()
    window.openai_key.set(secrets.token_hex())
    window.remember.set(True)
    window.toggle()
    wait(root, lambda: window.running)
    assert vault.password
    window.toggle()
    wait(root, lambda: window.service is None)
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.delenv("AGENT_BRIDGE_GATEWAY_KEY", raising=False)
    for child in root.winfo_children():
        child.destroy()
    second = GatewayWindow(root, port=unused_tcp_port, vault=vault)
    wait(root, lambda: second.running)
    assert second.gateway_key.get() == window.gateway_key.get()
    second.forget()
    assert vault.password is None
    second.toggle()
    wait(root, lambda: second.service is None)


def test_busy_port_and_invalid_proxy_do_not_claim_success(root, unused_tcp_port, monkeypatch):
    from agent_bridge.desktop import GatewayWindow

    monkeypatch.setenv("OPENAI_API_KEY", secrets.token_hex())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", unused_tcp_port))
        sock.listen()
        window = GatewayWindow(root, port=unused_tcp_port, vault=None)
        wait(root, lambda: "端口" in window.status.get())
        assert not window.running
    window.proxy.set("bad-url")
    window.toggle()
    assert not window.running and window.service is None
    assert "代理" in window.status.get()


def test_custom_model_list_selection_routes_to_same_provider_and_never_shares_keys(
    root, unused_tcp_port, monkeypatch
):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from threading import Thread

    from agent_bridge.desktop import GatewayWindow

    monkeypatch.setenv("NO_PROXY", "*")
    calls = []

    class Provider(BaseHTTPRequestHandler):
        def respond(self, data):
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data).encode())

        def do_GET(self):
            calls.append((self.path, self.headers.get("Authorization"), None))
            self.respond({"data": [{"id": "deepseek-chat"}, {"id": "vendor/qwen"}]})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            calls.append((self.path, self.headers.get("Authorization"), body))
            self.respond({"choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}]})

    with ThreadingHTTPServer(("127.0.0.1", 0), Provider) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        window = GatewayWindow(root, port=unused_tcp_port, vault=None)
        window.openai_key.set(secrets.token_hex())
        window.custom_button.invoke()
        assert not window.openai_key.get()
        assert not window.base_url.get() and not window.model.get()
        window.base_url.set(f"http://127.0.0.1:{server.server_port}/api/v1")
        secret = secrets.token_hex()
        window.openai_key.set(secret)
        window.fetch_button.invoke()
        window.fetch_button.invoke()
        wait(root, lambda: len(window.model_box["values"]) == 2)
        assert window.model_box["values"] == ("deepseek-chat", "vendor/qwen")
        assert calls == [("/api/v1/models", f"Bearer {secret}", None)]
        window.model_box.current(1)
        window.toggle()
        wait(root, lambda: window.running)
        client = http.client.HTTPConnection("127.0.0.1", unused_tcp_port, timeout=2)
        headers = {"x-api-key": window.gateway_key.get(), "Content-Type": "application/json"}
        client.request("GET", "/v1/models", headers=headers)
        local = json.load(client.getresponse())
        assert len(local["data"]) == 1
        assert "vendor/qwen" in local["data"][0]["display_name"]
        assert "OpenAI" not in local["data"][0]["display_name"]
        client.request(
            "POST",
            "/v1/messages",
            json.dumps(
                {
                    "model": local["data"][0]["id"],
                    "max_tokens": 32,
                    "messages": [{"role": "user", "content": "hello"}],
                }
            ),
            headers,
        )
        assert json.load(client.getresponse())["content"][0]["text"] == "ok"
        assert len(calls) == 2
        path, auth, body = calls[-1]
        assert path == "/api/v1/chat/completions" and auth == f"Bearer {secret}"
        assert body["model"] == "vendor/qwen"
        assert body["max_tokens"] == 32 and "max_completion_tokens" not in body
        client.close()
        window.toggle()
        wait(root, lambda: window.service is None)
        window.base_url.set("https://different.example/v1")
        assert not window.openai_key.get() and not window.model_box["values"]
        window.openai_button.invoke()
        assert window.base_url.get() == "https://api.openai.com/v1"
        assert window.openai_key.get() != secret
        server.shutdown()


def test_fetch_failure_preserves_manual_model_and_allows_start(root, unused_tcp_port, monkeypatch):
    from agent_bridge import desktop
    from agent_bridge.providers.openai_chat import ModelListError

    async def unavailable(config):
        raise ModelListError(404)

    monkeypatch.setattr(desktop, "fetch_models", unavailable)
    window = desktop.GatewayWindow(root, port=unused_tcp_port, vault=None)
    window.openai_key.set(secrets.token_hex())
    window.model.set("new-chat-id")
    window.fetch_button.invoke()
    wait(root, lambda: "手填" in window.model_hint.get())
    assert window.model.get() == "new-chat-id"
    window.toggle()
    wait(root, lambda: window.running)
    assert window.service.config.models["claude-sonnet-4-6"] == "new-chat-id"
    window.toggle()
    wait(root, lambda: window.service is None)


def test_slow_model_discovery_does_not_block_or_apply_stale_results(
    root, unused_tcp_port, monkeypatch
):
    import threading

    from agent_bridge import desktop

    started, release, done = threading.Event(), threading.Event(), threading.Event()

    async def slow(config):
        started.set()
        release.wait(3)
        done.set()
        return ("previous-model",)

    monkeypatch.setattr(desktop, "fetch_models", slow)
    window = desktop.GatewayWindow(root, port=unused_tcp_port, vault=None)
    window.openai_key.set(secrets.token_hex())
    window.fetch_button.invoke()
    wait(root, started.is_set)
    assert not done.is_set()
    window.custom_button.invoke()
    release.set()
    wait(root, done.is_set)
    root.after(180, lambda: done.clear())
    wait(root, lambda: not done.is_set())
    assert not window.model_box["values"]
    assert not window.model.get()


def test_saved_custom_credentials_are_isolated_from_openai_env(root, unused_tcp_port, monkeypatch):
    from agent_bridge.desktop import GatewayWindow

    custom_key = secrets.token_hex()
    vault = MemoryVault()
    first = GatewayWindow(root, port=unused_tcp_port, vault=vault)
    first.custom_button.invoke()
    first.base_url.set("https://provider.example/v1")
    first.openai_key.set(custom_key)
    first.model.set("glm-5")
    first.remember.set(True)
    first.toggle()
    wait(root, lambda: first.running)
    first.toggle()
    wait(root, lambda: first.service is None)
    for child in root.winfo_children():
        child.destroy()

    other = secrets.token_hex()
    monkeypatch.setenv("OPENAI_API_KEY", other)
    monkeypatch.setenv("OPENAI_MODEL", "gpt-5")
    second = GatewayWindow(root, port=unused_tcp_port, vault=vault)
    wait(root, lambda: second.running)
    cfg = second.service.config
    assert cfg.base_url == "https://provider.example/v1"
    assert cfg.upstream_key == custom_key
    assert cfg.models["claude-sonnet-4-6"] == "glm-5"
    assert other not in vault.password
    second.toggle()
    wait(root, lambda: second.service is None)


def test_dropdown_fetches_once_then_uses_cached_options(root, unused_tcp_port, monkeypatch):
    from agent_bridge import desktop

    calls = []

    async def options(config):
        calls.append(config.base_url)
        return ("gpt-5", "o3")

    monkeypatch.setattr(desktop, "fetch_models", options)
    window = desktop.GatewayWindow(root, port=unused_tcp_port, vault=None)
    box = window.model_box
    window.openai_key.set(secrets.token_hex())
    root.update()
    box.focus_force()
    root.update()
    x, y = box.winfo_width() - 7, box.winfo_height() // 2
    assert "arrow" in box.identify(x, y)
    box.event_generate("<ButtonPress-1>", x=x, y=y)
    box.event_generate("<ButtonRelease-1>", x=x, y=y)
    wait(root, lambda: box["values"] == ("gpt-5", "o3"))
    root.update()
    assert window.model_popup.winfo_ismapped()
    window.model_popup.rows.event_generate("<Escape>")
    root.update()
    assert not window.model_popup.winfo_ismapped()
    box.event_generate("<Down>")
    root.update()
    assert window.model_popup.winfo_ismapped()
    window.model_popup.rows.event_generate("<Escape>")
    root.update()
    assert not window.model_popup.winfo_ismapped()
    assert calls == ["https://api.openai.com/v1"]
    window.proxy.set("http://127.0.0.1:1")
    assert not box["values"]
    window.copy_alias()
    assert root.clipboard_get() == "claude-sonnet-4-6"


def test_old_vault_record_cannot_redirect_official_key(root, unused_tcp_port):
    from agent_bridge.desktop import GatewayWindow

    vault = MemoryVault()
    key = secrets.token_hex()
    vault.password = json.dumps(
        {
            "openai": key,
            "gateway": secrets.token_hex(),
            "model": "gpt-4.1",
            "proxy": "",
            "base_url": "https://untrusted.example/v1",
        }
    )
    window = GatewayWindow(root, vault=vault, port=unused_tcp_port)
    wait(root, lambda: window.running)
    assert window.service.config.base_url == "https://api.openai.com/v1"
    assert window.service.config.upstream_key == key
    window.toggle()
    wait(root, lambda: window.service is None)


def test_invalid_custom_url_never_receives_credentials(root, unused_tcp_port, monkeypatch):
    from agent_bridge import desktop

    async def unexpected(config):
        pytest.fail("Invalid destinations should be rejected before dispatch")

    monkeypatch.setattr(desktop, "fetch_models", unexpected)
    window = desktop.GatewayWindow(root, vault=None, port=unused_tcp_port)
    window.custom_button.invoke()
    for url in [
        "http://remote.example/v1",
        "https://user@remote.example/v1",
        "https://remote.example/v1?key=bad",
        "https://remote.example/v1/chat/completions",
        "https://remote.example/v1/models/",
        "https://remote.example/v1/responses",
    ]:
        window.base_url.set(url)
        window.openai_key.set(secrets.token_hex())
        window.model.set("glm-5")
        window.fetch_button.invoke()
        assert window._lookup is None
        window.toggle()
        assert window.service is None


def test_desktop_selects_responses_for_official_astra(root, unused_tcp_port):
    from agent_bridge.desktop import GatewayWindow

    window = GatewayWindow(root, port=unused_tcp_port, vault=None)
    window.openai_key.set(secrets.token_hex())
    window.model.set("gpt-6.3-astra")
    window.toggle()
    wait(root, lambda: window.running)
    assert window.service.config.api_for(window.model.get()) == "openai_responses"
    assert "Responses" in window.status.get()
    window.toggle()
    wait(root, lambda: window.service is None)


def test_long_model_list_scroll_drag_keyboard_and_cancel(root, unused_tcp_port):
    from agent_bridge.desktop import GatewayWindow

    window = GatewayWindow(root, port=unused_tcp_port, vault=None)
    box = window.model_box
    original = window.model.get()
    values = [f"model-{i:03d}" for i in range(180)] + ["gpt-6.3-astra"]
    box.configure(values=values)
    root.update()
    box.focus_force()
    root.update()
    x, y = box.winfo_width() - 7, box.winfo_height() // 2
    box.event_generate("<ButtonPress-1>", x=x, y=y)
    box.event_generate("<ButtonRelease-1>", x=x, y=y)
    root.update()
    popup = window.model_popup
    assert popup.winfo_ismapped()
    assert popup.winfo_y() >= 0 and popup.winfo_y() + popup.winfo_height() <= root.winfo_height()
    bar = popup.scrollbar
    assert bar.winfo_width() >= 12 and bar.winfo_ismapped()
    x = bar.winfo_width() // 2
    ys = [i for i in range(bar.winfo_height()) if "thumb" in bar.identify(x, i)]
    assert len(ys) >= 14, (ys, bar.winfo_height(), bar.get())
    bar.event_generate("<ButtonPress-1>", x=x, y=ys[len(ys) // 2])
    bar.event_generate("<B1-Motion>", x=x, y=bar.winfo_height() - 1)
    bar.event_generate("<ButtonRelease-1>", x=x, y=bar.winfo_height() - 1)
    root.update()
    assert bar.get()[1] == 1 and popup.winfo_ismapped()
    assert window.model.get() == original
    rows = popup.rows
    y = rows.bbox(len(values) - 1)[1] + 4
    rows.event_generate("<ButtonPress-1>", x=8, y=y)
    rows.event_generate("<ButtonRelease-1>", x=8, y=y)
    root.update()
    assert not popup.winfo_ismapped() and window.model.get() == "gpt-6.3-astra"
    box.event_generate("<Down>")
    root.update()
    rows.event_generate("<Up>")
    rows.event_generate("<Escape>")
    root.update()
    assert not popup.winfo_ismapped() and window.model.get() == "gpt-6.3-astra"
    box.event_generate("<Down>")
    root.update()
    rows.event_generate("<Up>")
    rows.event_generate("<Return>")
    root.update()
    assert window.model.get() == values[-2]
    box.event_generate("<Down>")
    root.update()
    window.proxy.set("http://localhost:1")
    assert not box["values"] and not popup.winfo_ismapped()
