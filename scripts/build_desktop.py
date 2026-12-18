"""Build portable desktop ZIPs with uv and the matching standalone CPython.

Run with Python 3.11+ and uv on PATH. No native host compiler, signing keys,
local config files, or installed project environment are used.
"""

import argparse
import io
import plistlib
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PYTHON = "3.12.16"
TARGETS = {
    "macOS-arm64": ("macos-aarch64-none", "aarch64-apple-darwin"),
    "macOS-x86_64": ("macos-x86_64-none", "x86_64-apple-darwin"),
    "Windows-x64": ("windows-x86_64-none", "x86_64-pc-windows-msvc"),
}
MAC_LAUNCHER = """#!/bin/sh
set -eu
runtime="$(cd "$(dirname "$0")/../Resources/runtime" && pwd)"
export TCL_LIBRARY="$runtime/lib/tcl9.0"
export TK_LIBRARY="$runtime/lib/tk9.0"
export SSL_CERT_FILE="${SSL_CERT_FILE:-$runtime/lib/python3.12/site-packages/certifi/cacert.pem}"
exec "$runtime/bin/python3.12" -I -B -m agent_bridge.desktop
"""


def windows_launcher(python: Path) -> bytes:
    # Use the same relocatable windowed executable stub as pip GUI scripts.
    stub = python / "Lib/site-packages/pip/_vendor/distlib/w64.exe"
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as script:
        script.writestr("__main__.py", "from agent_bridge.desktop import main\nmain()\n")
    return (
        stub.read_bytes() + b"#!<launcher_dir>\\runtime\\pythonw.exe -I -B\n" + archive.getvalue()
    )


def add_tree(z: zipfile.ZipFile, directory: Path, prefix: str) -> None:
    for path in sorted(directory.rglob("*")):
        rel = path.relative_to(directory)
        if path.is_symlink() or not path.is_file():
            continue
        if {"site-packages", "__pycache__", "include", "libs", "Scripts", "share"} & set(rel.parts):
            continue
        if rel.parts[0] == "bin" and rel.name != "python3.12":
            continue
        if path.suffix not in (".pyc", ".pyo"):
            z.write(path, prefix + rel.as_posix())


def build(target: str, temp: Path) -> None:
    runtime, platform = TARGETS[target]
    interpreter = f"cpython-{PYTHON}-{runtime}"
    python = temp / "interpreters" / interpreter
    wheels = temp / platform
    subprocess.run(
        [
            "uv",
            "python",
            "install",
            "--no-bin",
            "--no-registry",
            "--install-dir",
            python.parent,
            "--mirror",
            "https://github.com/astral-sh/python-build-standalone/releases/download",
            interpreter,
        ],
        check=True,
    )
    subprocess.run(
        [
            "uv",
            "pip",
            "install",
            "--target",
            wheels,
            "--python-version",
            PYTHON,
            "--python-platform",
            platform,
            "--only-binary",
            ":all:",
            "aiohttp==3.14.5",
            "PyYAML==6.0.4",
            "keyring==25.7.0",
            "certifi==2026.11.20",
        ],
        check=True,
    )

    destination = ROOT / "dist" / f"AgentBridge-{target}.zip"
    destination.parent.mkdir(exist_ok=True)
    write_archive(target, python, wheels, destination)
    print(destination)


def write_archive(target: str, python: Path, wheels: Path, destination: Path) -> None:
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as z:
        if target.startswith("macOS"):
            root = "AgentBridge.app/Contents/"
            prefix = root + "Resources/runtime/"
            site = prefix + "lib/python3.12/site-packages/"
            version = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"][
                "version"
            ]
            z.writestr(
                root + "Info.plist",
                plistlib.dumps(
                    {
                        "CFBundleExecutable": "AgentBridge",
                        "CFBundleName": "AgentBridge",
                        "CFBundleIconFile": "AgentBridge.icns",
                        "CFBundleIdentifier": "local.agentbridge.desktop",
                        "CFBundlePackageType": "APPL",
                        "CFBundleVersion": version,
                        "CFBundleShortVersionString": version,
                        "LSMinimumSystemVersion": "11.0",
                        "NSHighResolutionCapable": True,
                    }
                ),
            )
            z.write(ROOT / "scripts/AgentBridge.icns", root + "Resources/AgentBridge.icns")
            entry = zipfile.ZipInfo(root + "MacOS/AgentBridge")
            entry.create_system = 3
            entry.external_attr = 0o100755 << 16
            z.writestr(entry, MAC_LAUNCHER)
        else:
            prefix = "AgentBridge/runtime/"
            site = prefix + "Lib/site-packages/"
            z.writestr("AgentBridge/AgentBridge.exe", windows_launcher(python))
            z.write(
                python / "Lib/site-packages/pip/_vendor/distlib/LICENSE.txt",
                "AgentBridge/distlib-LICENSE.txt",
            )
        add_tree(z, python, prefix)
        add_tree(z, wheels, site)
        package = ROOT / "src/agent_bridge"
        for file in (*package.rglob("*.py"), *package.glob("assets/*.png")):
            z.write(file, site + file.relative_to(ROOT / "src").as_posix())


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        for target_name in args.target or TARGETS:
            build(target_name, Path(directory))
