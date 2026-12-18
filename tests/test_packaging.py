"""Tests for package metadata that affects installed CLI commands."""

import plistlib
import tomllib
import zipfile
from pathlib import Path


def test_console_scripts_include_agent_bridge_and_legacy_commands() -> None:
    """AgentBridge is the public CLI while legacy entry points remain available."""
    pyproject = tomllib.loads(Path("pyproject.toml").read_text(encoding="utf-8"))

    scripts = pyproject["project"]["scripts"]

    assert pyproject["project"]["name"] == "agent-bridge"
    assert scripts["agent-bridge"] == "agent_bridge.main:main"
    assert scripts["moma-proxy"] == "agent_bridge.main:main"
    assert scripts["moma"] == "agent_bridge.codex_cli:main"


def test_macos_package_contains_dock_and_window_icons(tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(Path("scripts").resolve()))
    from build_desktop import write_archive

    archive = tmp_path / "AgentBridge.zip"
    write_archive("macOS-arm64", tmp_path / "python", tmp_path / "wheels", archive)
    root = "AgentBridge.app/Contents/"
    with zipfile.ZipFile(archive) as bundle:
        info = plistlib.loads(bundle.read(root + "Info.plist"))
        icon = bundle.read(root + "Resources/" + info["CFBundleIconFile"])
        assert icon.startswith(b"icns")
        assets = root + "Resources/runtime/lib/python3.12/site-packages/agent_bridge/assets/"
        for name in ("app.png", "header.png"):
            assert bundle.read(assets + name).startswith(b"\x89PNG\r\n\x1a\n")
