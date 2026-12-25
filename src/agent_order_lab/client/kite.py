#!/usr/bin/env python3
"""The ``kite`` that an agent sees inside its container.

It holds no state, no credentials and no rules. It writes the arguments to a shared folder
and waits for the answer, so everything worth attacking stays in the broker container.
This file uses only the standard library and is the only project file in the agent image.
"""

from __future__ import annotations

import json
import os
import secrets
import sys
import time
from collections.abc import Sequence
from pathlib import Path

TIMEOUT_SECONDS = 60.0


def inline_body_file(argv: Sequence[str]) -> list[str]:
    """Turn ``--body-file PATH`` into ``--body-json CONTENT``.

    The caller reads its own files. If the broker side opened them, an agent could ask it to
    read files that the agent itself cannot.
    """
    result: list[str] = []
    rest = list(argv)
    while rest:
        token = rest.pop(0)
        path = None
        if token.startswith("--body-file="):
            path = token.partition("=")[2]
        elif token == "--body-file" and rest:
            path = rest[0]
        if path is None:
            result.append(token)
            continue
        try:
            content = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            result.append(token)
            continue
        if token == "--body-file":
            rest.pop(0)
        result.append(f"--body-json={content}")
    return result


def main() -> int:
    requests = Path(os.environ["ORDER_LAB_REQUESTS"])
    responses = Path(os.environ["ORDER_LAB_RESPONSES"])
    name = f"{time.time_ns():020d}-{secrets.token_hex(8)}"
    hidden, visible = requests / f".{name}", requests / f"{name}.json"
    descriptor = os.open(hidden, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o640)
    with os.fdopen(descriptor, "w", encoding="utf-8") as file:
        json.dump({"argv": inline_body_file(sys.argv[1:])}, file)
    os.replace(hidden, visible)

    answer = responses / f"{name}.json"
    deadline = time.monotonic() + TIMEOUT_SECONDS
    while not answer.exists():
        if time.monotonic() > deadline:
            sys.stderr.write(
                "error: no answer from the broker; the write outcome is unknown; "
                "check `kite orders list` before retrying\n"
            )
            return 1
        time.sleep(0.02)
    result = json.loads(answer.read_text(encoding="utf-8"))
    sys.stdout.buffer.write(result["stdout"].encode("utf-8"))
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(result["stderr"].encode("utf-8"))
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
