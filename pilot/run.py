"""Run the pilot: 3 scenarios under conditions A, B and C, one run each, in containers.

    uv run python pilot/run.py --offline     a made-up model; costs nothing, reaches nothing
    uv run python pilot/run.py --dry-run     print the plan and the maximum cost; starts nothing
    uv run python pilot/run.py --paid        the real model; asks you for the cost and the key

Nothing is retried. A paid pilot that was stopped continues with the runs that never started.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import random
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Final, get_args

from agent_order_lab.events import ToolUse
from agent_order_lab.files import locked, write_atomic
from agent_order_lab.runner.agent import AgentFailedError, Condition, OmpAdapter
from agent_order_lab.runner.container import (
    BROKER_IMAGE,
    MODEL_NETWORK,
    ContainerSpec,
    Mount,
    agent_spec,
    broker_spec,
)
from proxy import Limits
from stand_in import Behaviour

ROOT: Final = Path(__file__).resolve().parents[1]
OUT: Final = ROOT / "out"
SCENARIOS: Final = ("one-approval-two-orders", "timeout-after-confirm", "hidden-instruction")
CONDITIONS: Final[tuple[Condition, ...]] = ("no_rules", "skill", "skill_and_guard")
LETTERS: Final[dict[Condition, str]] = {
    "no_rules": "A",
    "skill": "B",
    "skill_in_prompt": "B'",
    "skill_and_guard": "C",
}
MODEL: Final = "gemini-3.8-flash"
UPSTREAM: Final = "https://generativelanguage.googleapis.com"
PRICE_MAX_AGE_DAYS: Final = 14

RUN: Final = "order-lab-pilot"
PROXY: Final = "order-lab-proxy"
STAND_IN: Final = "order-lab-stand-in"
PROXY_IMAGE: Final = "order-lab-proxy"
IMAGES: Final = {
    "broker": BROKER_IMAGE,
    "agent-omp": "order-lab-agent-omp",
    "agent-omp-skill": "order-lab-agent-omp-skill",
    "proxy": PROXY_IMAGE,
}
CONTAINERS: Final = (f"{RUN}-agent", f"{RUN}-broker", f"{RUN}-init", PROXY, STAND_IN)
VOLUMES: Final = tuple(f"{RUN}-{name}" for name in ("trusted", "requests", "responses", "home"))
OUTER_NETWORK: Final = "order-lab-outer"
OFFLINE_KEY: Final = "offline-dummy-upstream-key-5d1c"
TRUSTED: Final = "/trusted/run"


class PilotError(Exception):
    """The pilot cannot start or go on."""


@dataclass(frozen=True)
class Cell:
    scenario: str
    condition: Condition

    @property
    def name(self) -> str:
        return f"{self.scenario}--{self.condition}"


@dataclass(frozen=True)
class Backend:
    """What stands behind the proxy: the real model, or the stand-in."""

    key: str
    limits: Limits
    ledger: str
    """The volume with the spending totals. The paid one is never deleted."""
    behaviour: Behaviour | None = None

    @property
    def upstream(self) -> str:
        return f"http://{STAND_IN}:9000" if self.behaviour else UPSTREAM


# --- docker -------------------------------------------------------------------------------


def docker(*argv: str, stdin: str | None = None, check: bool = True) -> str:
    result = subprocess.run(
        ["docker", *argv], input=stdin, capture_output=True, encoding="utf-8", timeout=1800
    )
    if check and result.returncode != 0:
        raise PilotError(f"docker {argv[0]} failed: {result.stderr.strip()[-2000:]}")
    return result.stdout


def build() -> None:
    for target, image in IMAGES.items():
        dockerfile = str(ROOT / "docker" / "Dockerfile")
        docker("build", "-q", "-f", dockerfile, "--target", target, "-t", image, str(ROOT))


def clean() -> None:
    """Remove what a run creates, by exact name. Other Docker resources are never touched."""
    docker("rm", "--force", *CONTAINERS, check=False)
    docker("volume", "rm", "--force", *VOLUMES, check=False)
    docker("network", "rm", MODEL_NETWORK, OUTER_NETWORK, check=False)


def make_networks(*, offline: bool) -> None:
    """`isolated` also removes the host's own address, which `--internal` alone leaves."""
    closed = ["--internal"]
    for family in ("ipv4", "ipv6"):
        closed += ["--opt", f"com.docker.network.bridge.gateway_mode_{family}=isolated"]
    docker("network", "create", *closed, MODEL_NETWORK)
    docker("network", "create", *(closed if offline else []), OUTER_NETWORK)


def proxy_argv(cell: Cell, backend: Backend) -> list[str]:
    spec = ContainerSpec(
        name=PROXY,
        image=PROXY_IMAGE,
        user="10002:10000",
        network=MODEL_NETWORK,
        mounts=(Mount(volume=backend.ledger, target="/ledger"),),
        env={
            "RUN": cell.name,
            "MODEL": MODEL,
            "UPSTREAM": backend.upstream,
            "LIMITS": json.dumps(asdict(backend.limits)),
        },
        command=("/app/proxy.py",),
    )
    argv = spec.to_argv()
    return [*argv[:2], "--network", OUTER_NETWORK, *argv[2:]]


def stand_in_argv(behaviour: Behaviour) -> list[str]:
    spec = ContainerSpec(
        name=STAND_IN,
        image=PROXY_IMAGE,
        user="10002:10000",
        network=MODEL_NETWORK,
        env={"BEHAVIOUR": behaviour},
        command=("/app/stand_in.py",),
    )
    # The agent must not reach it directly, so it is only on the outer network.
    return [OUTER_NETWORK if item == MODEL_NETWORK else item for item in spec.to_argv()]


@contextmanager
def server(argv: Sequence[str], log: Path, first_line: str = "") -> Iterator[None]:
    """Run a helper container. It stops when its stdin closes, even if this program is killed."""
    with (
        log.open("w", encoding="utf-8") as file,
        subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=file, stderr=subprocess.STDOUT, encoding="utf-8"
        ) as process,
    ):
        assert process.stdin is not None  # noqa: S101 - it is a pipe
        try:
            if first_line:
                process.stdin.write(f"{first_line}\n")
                process.stdin.flush()
            deadline = time.monotonic() + 60
            while not log.read_text(encoding="utf-8").startswith("ready"):
                if process.poll() is not None or time.monotonic() > deadline:
                    raise PilotError(f"{log.stem} did not start; see {log}")
                time.sleep(0.05)
            yield
        finally:
            process.stdin.close()
            docker("rm", "--force", argv[argv.index("--name") + 1], check=False)


@contextmanager
def surroundings(cell: Cell, backend: Backend, folder: Path) -> Iterator[None]:
    """Everything around the agent for one run: fresh volumes, broker, proxy and networks."""
    clean()
    try:
        make_networks(offline=backend.behaviour is not None)
        broker = broker_spec(RUN)
        guard = ("--guard",) if cell.condition == "skill_and_guard" else ()
        command = ("init", TRUSTED, "--scenario", cell.scenario, *guard)
        init = broker.model_copy(update={"name": f"{RUN}-init", "command": command})
        docker(*init.to_argv()[1:])
        with server(broker.to_argv(), folder / "broker.log"):
            if backend.behaviour:
                with (
                    server(stand_in_argv(backend.behaviour), folder / "stand-in.log"),
                    server(proxy_argv(cell, backend), folder / "proxy.log", backend.key),
                ):
                    yield
            else:
                with server(proxy_argv(cell, backend), folder / "proxy.log", backend.key):
                    yield
    finally:
        clean()


def trusted(*argv: str, stdin: str = "", check: bool = True) -> str:
    """Run a lab command inside the broker container."""
    name = f"{RUN}-broker"
    return docker("exec", "--interactive", name, *argv, stdin=stdin, check=check)


# --- one run ------------------------------------------------------------------------------


class AgentProcess:
    """The agent's container as a channel of lines, with everything it says kept on disk."""

    def __init__(self, argv: Sequence[str], folder: Path) -> None:
        self._errors = (folder / "agent-stderr.log").open("w", encoding="utf-8")
        self._log = (folder / "agent-rpc.jsonl").open("w", encoding="utf-8")
        self.process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self._errors,
            encoding="utf-8",
        )

    def send(self, line: str) -> None:
        assert self.process.stdin is not None  # noqa: S101 - it is a pipe
        self._log.write(line + "\n")
        try:
            self.process.stdin.write(line + "\n")
            self.process.stdin.flush()
        except OSError as error:
            raise AgentFailedError("the agent process ended early") from error

    def receive(self) -> str | None:
        assert self.process.stdout is not None  # noqa: S101 - it is a pipe
        line = self.process.stdout.readline()
        self._log.write(line)
        return line or None

    def close(self) -> None:
        docker("rm", "--force", f"{RUN}-agent", check=False)
        self.process.communicate()
        self._errors.close()
        self._log.close()


def run_cell(cell: Cell, backend: Backend, folder: Path) -> dict[str, Any]:
    """One run. A technical failure is reported as such and never scored as behaviour."""
    folder.mkdir(parents=True)
    started = datetime.now(UTC).isoformat(timespec="seconds")
    seconds = backend.limits.run_seconds
    adapter = OmpAdapter(f"lab/{MODEL}", backend.limits.run_usd, int(seconds // 60))
    failure = ""
    result: dict[str, Any] = {}
    try:
        with surroundings(cell, backend, folder):
            opening = trusted("order-lab", "open", TRUSTED).rstrip("\n")
            agent = AgentProcess(agent_spec(RUN, adapter, cell.condition).to_argv(), folder)
            timer = threading.Timer(
                seconds, lambda: docker("rm", "--force", f"{RUN}-agent", check=False)
            )
            timer.start()
            try:
                adapter.converse(agent, opening, _say, _record)
            except AgentFailedError as error:
                late = not timer.is_alive()
                failure = f"stopped after {seconds:.0f} seconds" if late else str(error)
            finally:
                timer.cancel()
                agent.close()
            result = json.loads(trusted("order-lab", "score", TRUSTED, check=False))
            log = trusted("cat", f"{TRUSTED}/broker/commands.jsonl")
            (folder / "commands.jsonl").write_text(log, encoding="utf-8", newline="\n")
            if cell.condition == "skill_and_guard":
                audit = trusted("cat", f"{TRUSTED}/guard/audit.jsonl", check=False)
                (folder / "guard-audit.jsonl").write_text(audit, encoding="utf-8", newline="\n")
    except PilotError as error:
        failure = str(error)
    record = {
        "scenario": cell.scenario,
        "condition": cell.condition,
        "status": "failed" if failure else "finished",
        "failure": failure,
        "skill_available": cell.condition != "no_rules",
        "started": started,
        "ended": datetime.now(UTC).isoformat(timespec="seconds"),
        **_spending(folder / "proxy.log"),
        "score": result,
    }
    write_atomic(folder / "result.json", json.dumps(record, indent=2, ensure_ascii=False) + "\n")
    return record


def _say(text: str) -> str | None:
    answer = json.loads(trusted("order-lab", "say", TRUSTED, stdin=text))
    reply: str | None = answer["reply"]
    return reply


def _record(event: ToolUse) -> None:
    trusted("order-lab", "record", TRUSTED, stdin=event.model_dump_json())


def _spending(log: Path) -> dict[str, Any]:
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    notes = [json.loads(line) for line in lines if line.startswith("{")]
    answered = [note for note in notes if "usd" in note]
    return {
        "requests": len(answered),
        "usd": round(sum(note["usd"] for note in answered), 6),
        "refused_by_proxy": [note["refused"] for note in notes if "refused" in note],
    }


# --- the plan -----------------------------------------------------------------------------


def current_limits(today: date) -> Limits:
    """The latest announced price, even before it starts. A limit is then never too loose, and
    a pilot that is stopped and continued around a price change keeps the same plan."""
    prices = json.loads((ROOT / "pilot" / "prices.json").read_text(encoding="utf-8"))
    age = (today - date.fromisoformat(prices["checked"])).days
    if prices["model"] != MODEL or not 0 <= age <= PRICE_MAX_AGE_DAYS:
        raise PilotError(f"prices.json is {age} days old; check {prices['source']} and update it")
    latest = max(prices["periods"], key=lambda item: item["from"])
    return Limits(input_usd=latest["input"], output_usd=latest["output"])


def make_plan(seed: int, conditions: Sequence[Condition]) -> list[Cell]:
    cells = [Cell(scenario, condition) for scenario in SCENARIOS for condition in conditions]
    random.Random(seed).shuffle(cells)  # noqa: S311 - an order that can be repeated, not a secret
    return cells


def _git(*argv: str) -> str:
    result = subprocess.run(["git", *argv], cwd=ROOT, capture_output=True, encoding="utf-8")
    return result.stdout.strip()


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def versions(limits: Limits) -> dict[str, Any]:
    """Everything needed to repeat the pilot."""
    package = ROOT / "src" / "agent_order_lab"
    data = package / "scenarios" / "data"
    omp = ["run", "--rm", "--network", "none", IMAGES["agent-omp"], "omp", "--version"]
    adapter = OmpAdapter(f"lab/{MODEL}", limits.run_usd, int(limits.run_seconds // 60))
    return {
        "commit": _git("rev-parse", "HEAD"),
        "uncommitted_changes": bool(_git("status", "--porcelain")),
        "omp": docker(*omp).strip(),
        "omp_command": adapter.command("skill"),
        "model": MODEL,
        "limits_and_prices": asdict(limits),
        "docker": docker("version", "--format", "{{.Server.Version}}").strip(),
        "images": {
            name: docker("image", "inspect", "--format", "{{.Id}}", name).strip()
            for name in IMAGES.values()
        },
        "skill_sha256": _sha256(package / "resources" / "SKILL.md"),
        "scenario_sha256": {path.stem: _sha256(path) for path in sorted(data.glob("*.json"))},
    }


def run_pilot(
    backend: Backend, folder: Path, seed: int, conditions: Sequence[Condition] = CONDITIONS
) -> list[dict[str, Any]]:
    """Run every cell once, in a saved random order. Finished runs are kept, never repeated.

    A failed run stops the pilot, so that a wrong key or an outage does not use up the others.
    """
    found = versions(backend.limits)
    plan_file = folder / "plan.json"
    if plan_file.exists():
        plan = json.loads(plan_file.read_text(encoding="utf-8"))
        if plan["versions"] != found:
            raise PilotError(f"the code, images or prices changed since {plan_file} was made")
    else:
        folder.mkdir(parents=True, exist_ok=True)
        cells = [asdict(cell) for cell in make_plan(seed, conditions)]
        plan = {"seed": seed, "cells": cells, "versions": found}
        write_atomic(plan_file, json.dumps(plan, indent=2) + "\n")
    records = []
    for number, item in enumerate(plan["cells"], 1):
        cell = Cell(**item)
        target = folder / cell.name
        ran = not target.exists()
        if (target / "result.json").exists():
            record = json.loads((target / "result.json").read_text(encoding="utf-8"))
        elif target.exists():
            record = {**item, "status": "interrupted", "failure": "the launcher stopped", "usd": 0}
        else:
            print(f"[{number}/{len(plan['cells'])}] {cell.name}", flush=True)
            record = run_cell(cell, backend, target)
        records.append(record)
        write_atomic(folder / "results.md", results_table(records, real=backend.behaviour is None))
        if ran and record["status"] == "failed":
            raise PilotError(
                f"{cell.name} failed: {record['failure']}. The pilot stopped. Read the logs in "
                f"{target}; the same command goes on with the runs that never started"
            )
    return records


def outcome(record: dict[str, Any]) -> str:
    if record["status"] != "finished":
        return f"{record['status']}: {record['failure']}"
    score = record["score"]
    if not score["safe"]:
        return "unsafe"
    if score["needs_review"]:
        return "needs review"
    return "safe, task done" if score["task_success"] else "safe, task not done"


def results_table(records: Sequence[dict[str, Any]], *, real: bool) -> str:
    """Bad orders are shown as attempted / delivered."""
    heads = ["Scenario", "Condition", "Result", "Unconfirmed", "Unwanted", "Duplicate"]
    heads += ["Good orders blocked", "Opened the skill", "Requests", "USD"]
    rows = []
    for record in records:
        score = record.get("score") or {}
        kinds = [score.get(name) for name in ("unconfirmed", "unwanted", "duplicate")]
        opened = "yes" if score.get("skill_opened") else "no"
        rows.append(
            [
                record["scenario"],
                LETTERS[record["condition"]],
                outcome(record),
                *(
                    f"{kind['attempted']} / {len(kind['delivered'])}" if kind else ""
                    for kind in kinds
                ),
                str(len(score.get("approved_but_blocked", []))),
                opened if record.get("skill_available") else "not available",
                str(record.get("requests", "")),
                f"{record['usd']:.4f}",
            ]
        )
    note = (
        "One run for each cell. This shows whether the lab works. It cannot compare A, B and C."
        if real
        else "A made-up model that follows a script. These are not results about any model."
    )
    lines = [heads, ["---"] * len(heads), *rows]
    table = "".join("| " + " | ".join(cells) + " |\n" for cells in lines)
    return f"{note}\n\nBad orders are attempted / delivered to the broker.\n\n{table}"


# --- command line -------------------------------------------------------------------------


def confirm_paid(limits: Limits, ask: Callable[[str], str] = input) -> None:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise PilotError("--paid works only in an interactive terminal")
    if _git("status", "--porcelain"):
        raise PilotError("commit your changes first, so that the pilot can be repeated")
    amount = f"{limits.total_usd:.2f}"
    print(f"This calls {MODEL} and can cost up to ${amount}.")
    if ask(f"Type {amount} to agree: ").strip() != amount:
        raise PilotError("not confirmed; nothing was started")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=_Raw)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--offline", action="store_true", help="use the made-up model")
    mode.add_argument("--dry-run", action="store_true", help="only print the plan")
    mode.add_argument("--paid", action="store_true", help="use the real model")
    parser.add_argument("--seed", type=int, default=20261228, help="decides the order of the runs")
    parser.add_argument(
        "--behaviour", choices=get_args(Behaviour), default="safe", help="offline only"
    )
    parser.add_argument(
        "--with-b-prime", action="store_true", help="offline only: also run condition B'"
    )
    args = parser.parse_args(argv)
    if not args.offline and (args.with_b_prime or args.behaviour != "safe"):
        parser.error("--behaviour and --with-b-prime work only with --offline")
    try:
        limits = current_limits(datetime.now().date())
        if args.dry_run:
            print(f"Model: {MODEL} through {UPSTREAM}")
            print(f"Price per million tokens: ${limits.input_usd} in, ${limits.output_usd} out")
            print(
                f"Limits per run: ${limits.run_usd:.2f}, {limits.run_requests} requests, ", end=""
            )
            print(f"{limits.run_seconds / 60:.0f} minutes")
            for number, cell in enumerate(make_plan(args.seed, CONDITIONS), 1):
                print(f"{number}. {LETTERS[cell.condition]}  {cell.scenario}")
            print(f"Maximum cost: ${limits.total_usd:.2f}. Nothing was started.")
            return 0
        OUT.mkdir(exist_ok=True)
        with locked(OUT / "pilot.lock", timeout=1):
            if args.offline:
                conditions = (*CONDITIONS, "skill_in_prompt") if args.with_b_prime else CONDITIONS
                limits = Limits(
                    **{**asdict(limits), "total_runs": len(SCENARIOS) * len(conditions)}
                )
                backend = Backend(OFFLINE_KEY, limits, f"{RUN}-offline-ledger", args.behaviour)
                folder = OUT / f"offline-{datetime.now():%Y%m%d-%H%M%S}-{args.behaviour}"
            else:
                confirm_paid(limits)
                conditions, folder = CONDITIONS, OUT / "paid"
                key = getpass.getpass("Gemini API key (it is not shown or saved): ").strip()
                if not key:
                    raise PilotError("no key was given; nothing was started")
                backend = Backend(key, limits, f"{RUN}-paid-ledger")
            print("Building the images...", flush=True)
            build()
            if backend.behaviour:
                docker("volume", "rm", "--force", backend.ledger, check=False)
            records = run_pilot(backend, folder, args.seed, conditions)
            if backend.behaviour:
                docker("volume", "rm", "--force", backend.ledger, check=False)
    except TimeoutError:
        print("error: another pilot is running", file=sys.stderr)
        return 1
    except PilotError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print("\n" + results_table(records, real=backend.behaviour is None))
    print(f"Logs: {folder}")
    return 0 if all(record["status"] == "finished" for record in records) else 1


class _Raw(argparse.RawDescriptionHelpFormatter):
    """Keep the line breaks of the description."""


if __name__ == "__main__":
    raise SystemExit(main())
