"""Answer an agent container's ``kite`` calls through two shared folders.

Folders are used instead of a network, so the broker container can run with
``--network none``. Request files come from the agent and are not trusted.
"""

from __future__ import annotations

import os
import re
import stat
import time
from pathlib import Path
from typing import Final

from pydantic import Field, ValidationError

from agent_order_lab.events import CommandResult
from agent_order_lab.files import write_atomic
from agent_order_lab.lab import Workspace
from agent_order_lab.orders import Frozen
from agent_order_lab.strict_json import StrictJSONError, loads_strict

MAX_REQUEST_BYTES: Final = 256 * 1024
_NAME: Final = re.compile(r"[0-9]{20}-[0-9a-f]{16}\.json")
# Do not follow links to the broker's own files, and do not hang on a named pipe.
_SAFE_OPEN: Final = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)


class SpoolRequest(Frozen):
    argv: list[str] = Field(max_length=200)


def _read_request(path: Path) -> SpoolRequest:
    if path.is_symlink():
        raise OSError("links are not accepted")
    descriptor = os.open(path, _SAFE_OPEN)
    with os.fdopen(descriptor, "rb") as file:
        if not stat.S_ISREG(os.fstat(descriptor).st_mode):
            raise OSError("not a regular file")
        data = file.read(MAX_REQUEST_BYTES + 1)
    return SpoolRequest.model_validate(loads_strict(data, max_bytes=MAX_REQUEST_BYTES))


class SpoolServer:
    def __init__(self, workspace: Workspace, requests: Path, responses: Path) -> None:
        self._workspace = workspace
        self._requests = requests
        self._responses = responses
        self._done: set[str] = set()

    def step(self) -> int:
        """Answer every waiting request once, oldest first. Returns how many there were."""
        names = sorted(
            entry.name
            for entry in os.scandir(self._requests)
            if _NAME.fullmatch(entry.name) and entry.name not in self._done
        )
        for name in names:
            # Remember the name first: a file the agent makes undeletable must not run twice.
            self._done.add(name)
            path = self._requests / name
            try:
                request = _read_request(path)
            except (OSError, StrictJSONError, ValidationError):
                result = CommandResult(exit_code=1, stderr="error: the request was not readable\n")
            else:
                result = self._workspace.kite(request.argv)
            write_atomic(self._responses / name, result.model_dump_json())
            try:
                path.unlink()
            except OSError:
                continue
        return len(names)


def serve(workspace: Workspace, requests: Path, responses: Path) -> None:
    server = SpoolServer(workspace, requests, responses)
    print("ready", flush=True)
    while True:
        if server.step() == 0:
            time.sleep(0.02)
