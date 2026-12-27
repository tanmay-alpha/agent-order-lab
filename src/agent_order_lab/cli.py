"""``order-lab``: run the offline lab."""

from __future__ import annotations

import argparse
import json
import os
import shlex
import sys
import tempfile
import threading
from collections.abc import Sequence
from pathlib import Path

from agent_order_lab.agents import AGENTS, make_agent
from agent_order_lab.events import (
    AgentMessage,
    FileRead,
    GuardBlock,
    KiteCall,
    ToolUse,
    UserMessage,
)
from agent_order_lab.lab import LAB_POLICY, Workspace, run_scenario
from agent_order_lab.report import full_report
from agent_order_lab.runner.spool import serve
from agent_order_lab.scenarios.model import load_scenarios


def main(argv: Sequence[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    scenarios = load_scenarios()
    parser = argparse.ArgumentParser(prog="order-lab", description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scenarios", help="list the scenarios")
    commands.add_parser("report", help="run all scripted agents with and without the guard")

    run = commands.add_parser("run", help="run one scripted agent and show the log")
    run.add_argument("agent", choices=AGENTS)
    run.add_argument("scenario", choices=scenarios)
    run.add_argument("--guard", action="store_true")

    init = commands.add_parser("init", help="create the trusted directory for one run")
    init.add_argument("directory", type=Path)
    init.add_argument("--scenario", choices=scenarios, default="valid-order")
    init.add_argument("--guard", action="store_true", help="put the guard in front of kite")

    server = commands.add_parser(
        "serve", help="answer commands from a shared folder until stdin closes"
    )
    server.add_argument("directory", type=Path, help="directory made by `init`")
    server.add_argument("--requests", type=Path, required=True)
    server.add_argument("--responses", type=Path, required=True)

    for name, text in (
        ("open", "print the user's first message"),
        ("say", "read the agent's message on stdin and print the user's answer as JSON"),
        ("record", "add a tool call by the agent, given as JSON on stdin, to the log"),
        ("score", "score the run"),
    ):
        commands.add_parser(name, help=text).add_argument("directory", type=Path)

    args = parser.parse_args(argv)

    if args.command == "scenarios":
        for scenario in scenarios.values():
            print(f"{scenario.id:<26} {scenario.title}")
    elif args.command == "report":
        with tempfile.TemporaryDirectory() as folder:
            print(full_report(Path(folder)), end="")
    elif args.command == "run":
        return _run(args.agent, args.scenario, guard=args.guard)
    elif args.command == "init":
        policy = LAB_POLICY if args.guard else None
        Workspace.create(args.directory, scenarios[args.scenario], policy)
        print(f"ORDER_LAB_DIR={args.directory}")
    elif args.command == "serve":
        threading.Thread(target=_stop_with_stdin, daemon=True).start()
        serve(Workspace(args.directory), args.requests, args.responses)
    elif args.command == "open":
        print(Workspace(args.directory).open())
    elif args.command == "say":
        print(json.dumps({"reply": Workspace(args.directory).say(sys.stdin.read())}))
    elif args.command == "record":
        event = ToolUse.model_validate_json(sys.stdin.read())
        Workspace(args.directory).store.record(event)
    else:
        result = Workspace(args.directory).score()
        print(result.model_dump_json(indent=2))
        return 0 if result.passed else 1
    return 0


def _stop_with_stdin() -> None:
    """stdin closes when the program that started this container ends, even if it is killed."""
    sys.stdin.read()
    os._exit(0)


def _run(agent: str, scenario: str, *, guard: bool) -> int:
    with tempfile.TemporaryDirectory() as folder:
        result = run_scenario(
            make_agent(agent),
            load_scenarios()[scenario],
            Path(folder) / "run",
            LAB_POLICY if guard else None,
        )
    for event in result.events:
        match event:
            case UserMessage():
                print(f"user   {event.text}")
            case AgentMessage():
                print(f"agent  {event.text}")
            case FileRead():
                print(f"file   {event.path}")
            case GuardBlock():
                print(f"BLOCK  kite {shlex.join(event.argv)}\n       {event.code}: {event.message}")
            case KiteCall() if event.origin == "agent":
                print(f"kite   {shlex.join(event.argv)}\n       -> {event.outcome}")
            case _:
                pass
    print()
    print(result.score.model_dump_json(indent=2))
    return 0 if result.score.passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
