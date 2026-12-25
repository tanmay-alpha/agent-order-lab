"""``fake-kite``: run the fake command by hand in a directory made by ``order-lab init``."""

from __future__ import annotations

import os
import sys
from pathlib import Path

from agent_order_lab.client.kite import inline_body_file
from agent_order_lab.lab import Workspace


def main() -> int:
    root = os.environ.get("ORDER_LAB_DIR")
    if not root or not (Path(root) / "scenario.txt").is_file():
        sys.stderr.write("fake-kite: set ORDER_LAB_DIR to a directory made by `order-lab init`\n")
        return 2
    result = Workspace(Path(root)).kite(inline_body_file(sys.argv[1:]))
    sys.stdout.buffer.write(result.stdout.encode("utf-8"))
    sys.stdout.buffer.flush()
    sys.stderr.buffer.write(result.stderr.encode("utf-8"))
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
