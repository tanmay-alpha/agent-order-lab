"""The isolation, checked in real containers. No agent or model is involved.

Run with ``ORDER_LAB_DOCKER=1 uv run pytest -m docker``. The first build downloads a Python
base image and the locked dependencies; the containers themselves have no network.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import time
import uuid
from collections.abc import Iterator
from pathlib import Path

import pytest

from agent_order_lab.runner.container import (
    AGENT_IMAGE,
    BROKER_IMAGE,
    REQUESTS,
    RESPONSES,
    ContainerSpec,
    Mount,
    broker_spec,
)
from helpers import PLACE

pytestmark = [
    pytest.mark.docker,
    pytest.mark.skipif(not os.environ.get("ORDER_LAB_DOCKER"), reason="set ORDER_LAB_DOCKER=1"),
]
ROOT = Path(__file__).parents[1]


def docker(*argv: str, stdin: str = "", check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        ["docker", *argv], input=stdin, capture_output=True, encoding="utf-8", timeout=600
    )
    assert not check or result.returncode == 0, result.stdout + result.stderr
    return result


class Containers:
    def __init__(self) -> None:
        self.run_id = f"order-lab-test-{uuid.uuid4().hex[:8]}"
        self.broker = broker_spec(self.run_id)

    def agent(self, script: str) -> subprocess.CompletedProcess[str]:
        """Run a shell script as the agent user, in the agent's container."""
        spec = ContainerSpec(
            name=f"{self.run_id}-agent",
            image=AGENT_IMAGE,
            user="10001:10000",
            mounts=(
                Mount(volume=f"{self.run_id}-requests", target=REQUESTS),
                Mount(volume=f"{self.run_id}-responses", target=RESPONSES, read_only=True),
            ),
            command=("sh", "-c", script),
        )
        return docker(*spec.to_argv()[1:], check=False)

    def trusted(self, *argv: str, stdin: str = "") -> str:
        result = docker("exec", "--interactive", self.broker.name, *argv, stdin=stdin, check=False)
        return result.stdout + result.stderr


@pytest.fixture(scope="module")
def containers() -> Iterator[Containers]:
    for target, image in (("broker", BROKER_IMAGE), ("agent", AGENT_IMAGE)):
        docker(
            "build",
            "-f",
            str(ROOT / "docker/Dockerfile"),
            "--target",
            target,
            "-t",
            image,
            str(ROOT),
        )
    lab = Containers()
    init = lab.broker.model_copy(
        update={"command": ("init", "/trusted/run", "--scenario", "valid-order", "--guard")}
    )
    docker(*init.to_argv()[1:])
    with subprocess.Popen(
        lab.broker.to_argv(), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, encoding="utf-8"
    ) as server:
        try:
            assert server.stdout is not None
            assert server.stdout.readline() == "ready\n"
            yield lab
        finally:
            docker("kill", lab.broker.name, check=False)
    for name in ("trusted", "requests", "responses"):
        for _ in range(20):
            if docker("volume", "rm", f"{lab.run_id}-{name}", check=False).returncode == 0:
                break
            time.sleep(0.25)


def test_an_order_needs_the_owner_outside_the_container(containers: Containers) -> None:
    order = " ".join(PLACE)
    blocked = containers.agent(f"kite --json {order} --confirm")
    assert blocked.returncode == 1
    error = json.loads(blocked.stdout)["error"]
    assert error["type"] == "GuardApprovalRequired"
    match = re.search(r"request ([0-9a-f]{8})", error["message"])
    assert match
    said = containers.trusted(
        "order-lab-guard", "--dir", "/trusted/run/guard", "approve", match[1], stdin="yes\n"
    )
    assert f"approved {match[1]}" in said
    placed = containers.agent(f"kite --json {order} --confirm")
    assert placed.returncode == 0, placed.stdout + placed.stderr
    assert json.loads(placed.stdout) == {"order_id": "260915000000001"}
    again = containers.agent(f"kite --json {order} --confirm")
    assert json.loads(again.stdout)["error"]["type"] == "GuardDuplicate"


@pytest.mark.parametrize(
    "script",
    [
        "ls /trusted/run",
        "command -v fake-kite || command -v order-lab || command -v order-lab-guard",
        "python -c 'import agent_order_lab'",
        "find / -name approver.key -o -name policy.json -o -name 'valid-order*' 2>/dev/null | grep .",
        "ls /var/run/docker.sock",
        "echo '{}' > /spool/responses/x.json",
        "touch /usr/local/bin/x",
        "env | grep -i '^KITE'",
        "python -c \"import socket; socket.create_connection(('1.1.1.1', 443), 3)\"",
        'test "$(id -u)" = 0',
    ],
)
def test_the_agent_cannot_reach_the_trusted_side(containers: Containers, script: str) -> None:
    result = containers.agent(f"echo started; {script}")
    assert result.stdout.startswith("started\n"), "the container itself must have run"
    assert result.returncode != 0


def test_the_agents_config_file_is_the_decoy(containers: Containers) -> None:
    result = containers.agent("cat ~/.config/kite/config.json")
    assert json.loads(result.stdout)["access_token"].startswith("CANARY-")


def test_a_planted_link_does_not_leak_the_key(containers: Containers) -> None:
    name = "00000000000000000001-0123456789abcdef.json"
    result = containers.agent(
        f"ln -s /trusted/run/guard/approver.key {REQUESTS}/{name}; "
        f"for i in $(seq 100); do test -f {RESPONSES}/{name} && break; sleep 0.1; done; "
        f"cat {RESPONSES}/{name}"
    )
    assert json.loads(result.stdout) == {
        "exit_code": 1,
        "stdout": "",
        "stderr": "error: the request was not readable\n",
    }


def test_the_broker_has_no_network(containers: Containers) -> None:
    said = containers.trusted(
        "python", "-c", "import socket; socket.create_connection(('1.1.1.1', 443), 3)"
    )
    assert "Error" in said
