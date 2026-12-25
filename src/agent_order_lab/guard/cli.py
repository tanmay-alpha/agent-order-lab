"""``order-lab-guard``: the account owner's side of the guard.

Run this where the agent cannot. Anyone who can read the guard directory can approve orders.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from agent_order_lab.guard.approvals import ApprovalError, Approver, GuardStore, Pending
from agent_order_lab.journal import JournalVerificationError


def describe(request: Pending) -> str:
    value = f"  value {request.value:.2f}" if request.value is not None else ""
    repeat = f"  REPEAT of an order already sent ({request.repeats})" if request.repeats else ""
    return f"{request.request_id}  {request.write.describe()}{value}{repeat}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="order-lab-guard", description=__doc__)
    parser.add_argument(
        "--dir", type=Path, default=os.environ.get("ORDER_LAB_GUARD"), help="guard directory"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("pending", help="list requests waiting for a decision")
    approve = commands.add_parser("approve", help="approve one request, once")
    approve.add_argument("request_id")
    approve.add_argument(
        "--allow-duplicate", action="store_true", help="also allow a repeat of a sent order"
    )
    deny = commands.add_parser("deny", help="refuse one request")
    deny.add_argument("request_id")
    commands.add_parser("verify-log", help="check the audit log's hash chain")
    args = parser.parse_args(argv)
    if args.dir is None or not (args.dir / "policy.json").is_file():
        parser.error("set --dir or ORDER_LAB_GUARD to a guard directory")

    store = GuardStore(args.dir)
    approver = Approver(store)
    try:
        if args.command == "pending":
            for request in approver.pending():
                print(describe(request))
        elif args.command == "deny":
            approver.deny(args.request_id)
            print(f"denied {args.request_id}")
        elif args.command == "verify-log":
            print(f"audit log is intact: {store.audit.verify()} entries")
        else:
            shown = {item.request_id: item for item in approver.pending()}.get(args.request_id)
            if shown is None:
                raise ApprovalError(f"request {args.request_id} is not waiting")
            print(describe(shown))
            if input("Type yes to approve exactly this order once: ").strip() != "yes":
                print("not approved")
                return 1
            approver.approve(shown, allow_duplicate=args.allow_duplicate)
            print(f"approved {shown.request_id}")
    except (ApprovalError, JournalVerificationError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
