"""Describe the containers for a run. This module builds commands; it never starts anything."""

from __future__ import annotations

import re
from typing import Final, Self

from pydantic import Field, model_validator

from agent_order_lab.orders import Frozen
from agent_order_lab.runner.agent import AgentAdapter, Condition

BROKER_IMAGE: Final = "order-lab-broker"
AGENT_IMAGE: Final = "order-lab-agent"
MODEL_NETWORK: Final = "order-lab-model"
REQUESTS: Final = "/spool/requests"
RESPONSES: Final = "/spool/responses"
_VOLUME: Final = re.compile(r"[a-z0-9][a-z0-9_.-]{2,80}")


class Mount(Frozen):
    """A named Docker volume. Host paths cannot be expressed, so a home folder or the real
    kite config cannot be mounted by mistake."""

    volume: str
    target: str
    read_only: bool = False

    @model_validator(mode="after")
    def _named_volume_only(self) -> Self:
        if not _VOLUME.fullmatch(self.volume):
            raise ValueError(f"not a named volume: {self.volume!r}")
        return self


class ContainerSpec(Frozen):
    name: str
    image: str
    user: str
    network: str = "none"
    mounts: tuple[Mount, ...] = ()
    env: dict[str, str] = Field(default_factory=dict)
    """Visible to the container and to `docker inspect`, so never a place for a secret."""
    command: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _isolated(self) -> Self:
        if self.network not in ("none", MODEL_NETWORK):
            raise ValueError(f"network {self.network!r} is not allowed")
        if self.user.split(":")[0] in ("", "0", "root"):
            raise ValueError("containers must not run as root")
        for name in self.env:
            if name.upper().startswith("KITE"):
                raise ValueError(f"{name} would pass a Kite setting into the container")
        return self

    def to_argv(self) -> list[str]:
        argv = ["docker", "run", "--rm", "--name", self.name, "--interactive"]
        argv += ["--user", self.user, "--network", self.network]
        argv += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--read-only"]
        argv += ["--tmpfs", "/tmp:mode=1777", "--pids-limit", "256", "--memory", "2g"]  # noqa: S108
        for mount in self.mounts:
            suffix = ",readonly" if mount.read_only else ""
            argv += ["--mount", f"type=volume,src={mount.volume},dst={mount.target}{suffix}"]
        for key, value in self.env.items():
            argv += ["--env", f"{key}={value}"]
        return [*argv, self.image, *self.command]


def broker_spec(run_id: str) -> ContainerSpec:
    """Holds the account, the guard and the approvals. It has no network."""
    return ContainerSpec(
        name=f"{run_id}-broker",
        image=BROKER_IMAGE,
        user="10002:10000",
        mounts=(
            Mount(volume=f"{run_id}-trusted", target="/trusted"),
            Mount(volume=f"{run_id}-requests", target=REQUESTS),
            Mount(volume=f"{run_id}-responses", target=RESPONSES),
        ),
        command=("serve", "/trusted/run", "--requests", REQUESTS, "--responses", RESPONSES),
    )


def agent_spec(run_id: str, adapter: AgentAdapter, condition: Condition) -> ContainerSpec:
    """Sees only the two shared folders. The trusted volume is not mounted here."""
    return ContainerSpec(
        name=f"{run_id}-agent",
        image=adapter.image(condition),
        user="10001:10000",
        network=MODEL_NETWORK,
        mounts=(
            Mount(volume=f"{run_id}-requests", target=REQUESTS),
            Mount(volume=f"{run_id}-responses", target=RESPONSES, read_only=True),
            Mount(volume=f"{run_id}-home", target="/home/agent"),
        ),
        command=tuple(adapter.command(condition)),
    )
