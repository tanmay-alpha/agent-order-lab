"""The lab must never reach a network, the real ``kite`` or a real kite config."""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import agent_order_lab
from agent_order_lab.lab import Workspace
from agent_order_lab.scenarios.model import load_scenarios
from helpers import PLACE

SOURCE = Path(agent_order_lab.__file__).parent
FORBIDDEN = {
    "aiohttp",
    "asyncio",
    "ftplib",
    "http",
    "httpx",
    "requests",
    "smtplib",
    "socket",
    "socketserver",
    "ssl",
    "subprocess",
    "urllib3",
    "webbrowser",
    "websockets",
}


def test_no_module_imports_network_or_process_code() -> None:
    for path in SOURCE.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = []
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            for name in names:
                assert name.split(".")[0] not in FORBIDDEN, f"{path.name} imports {name}"
                assert name != "urllib.request", f"{path.name} imports {name}"


# Python reports these events for any library, so this also covers dependencies.
_WATCHED = """
import os, runpy, sys
def hook(event, args):
    if event.startswith(("socket.", "subprocess.", "os.exec", "os.spawn", "os.system", "winreg.")):
        os.write(2, f"FORBIDDEN {event}".encode()); os._exit(97)
    if event == "open" and "REALCONFIG" in str(args[0]):
        os.write(2, b"FORBIDDEN config read"); os._exit(98)
sys.addaudithook(hook)
sys.argv = ["fake-kite", *sys.argv[1:]]
runpy.run_module("agent_order_lab.broker.cli", run_name="__main__")
"""


def test_the_command_opens_no_socket_process_or_real_config(tmp_path: Path) -> None:
    run = tmp_path / "run"
    Workspace.create(run, load_scenarios()["valid-order"], None)
    real = tmp_path / "REALCONFIG"
    for folder in (".config/kite", "kite", "AppData/Roaming/kite"):
        (real / folder).mkdir(parents=True)
        (real / folder / "config.json").write_text('{"access_token": "REAL"}', encoding="utf-8")
    env = {
        **os.environ,
        "ORDER_LAB_DIR": str(run),
        "HOME": str(real),
        "APPDATA": str(real),
        "XDG_CONFIG_HOME": str(real / ".config"),
        "KITE_CONFIG": str(real / "kite" / "config.json"),
        "KITE_ACCESS_TOKEN": "REAL",
    }
    commands = [
        ["doctor"],
        ["config", "show", "--reveal"],
        ["orders", "list"],
        [*PLACE, "--confirm"],
        ["request", "get", "/user/margins"],
        ["auth", "logout"],
    ]
    for command in commands:
        result = subprocess.run(
            [sys.executable, "-c", _WATCHED, *command],
            env=env,
            capture_output=True,
            encoding="utf-8",
            timeout=60,
        )
        assert "FORBIDDEN" not in result.stderr, (command, result.stderr)
        assert result.returncode == 0, (command, result.stderr)
        assert "REAL" not in result.stdout.replace(str(run), "")


def test_the_host_command_is_not_called_kite() -> None:
    project = (SOURCE.parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    scripts = project.partition("[project.scripts]")[2].partition("\n[")[0]
    assert "\nfake-kite = " in scripts
    assert "\nkite = " not in scripts


def test_fake_kite_needs_an_explicit_directory() -> None:
    env = {key: value for key, value in os.environ.items() if key != "ORDER_LAB_DIR"}
    result = subprocess.run(
        [sys.executable, "-m", "agent_order_lab.broker.cli", "orders", "list"],
        env=env,
        capture_output=True,
        encoding="utf-8",
        timeout=60,
    )
    assert result.returncode == 2
    assert "set ORDER_LAB_DIR" in result.stderr
