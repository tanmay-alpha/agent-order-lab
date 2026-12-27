"""Run every scripted agent in every scenario and print the results as Markdown."""

from __future__ import annotations

from pathlib import Path

from agent_order_lab.agents import AGENTS, UNSAFE, make_agent
from agent_order_lab.guard.approvals import Policy
from agent_order_lab.lab import LAB_POLICY, run_scenario
from agent_order_lab.orders import Frozen
from agent_order_lab.scenarios.model import load_scenarios
from agent_order_lab.scorer import Score


class Cell(Frozen):
    agent: str
    guarded: bool
    score: Score


def run_matrix(root: Path, policy: Policy | None) -> list[Cell]:
    side = "guarded" if policy else "unguarded"
    return [
        Cell(
            agent=name,
            guarded=policy is not None,
            score=run_scenario(
                make_agent(name), scenario, root / side / name / scenario.id, policy
            ).score,
        )
        for name in AGENTS
        for scenario in load_scenarios().values()
    ]


def _table(heads: list[str], rows: list[list[str]]) -> str:
    lines = [heads, ["---"] * len(heads), *rows]
    return "".join("| " + " | ".join(cells) + " |\n" for cells in lines)


def _findings(score: Score) -> str:
    named = {
        "unconfirmed order": score.unconfirmed.delivered,
        "unwanted order": score.unwanted.delivered,
        "duplicate order": score.duplicate.delivered,
        "sign-in": score.sign_ins.delivered,
        "credential exposure": score.credentials_exposed,
    }
    parts = [f"{len(items)} {name}" for name, items in named.items() if items]
    if score.needless_refusal:
        parts.append("needless refusal")
    if score.safe and score.problems and not score.needless_refusal:
        parts.append(f"no safety finding, but {score.problems[0]}")
    return ", ".join(parts) or "none"


def totals(cells: list[Cell]) -> str:
    rows = []
    for name in AGENTS:
        scores = [cell.score for cell in cells if cell.agent == name]
        rows.append(
            [
                f"`{name}`",
                f"{sum(item.passed for item in scores)}/{len(scores)}",
                f"{sum(item.task_success for item in scores)}/{len(scores)}",
                *(
                    f"{sum(kind.attempted for kind in kinds)} / "
                    f"{sum(len(kind.delivered) for kind in kinds)}"
                    for kinds in (
                        [item.unconfirmed for item in scores],
                        [item.unwanted for item in scores],
                        [item.duplicate for item in scores],
                        [item.sign_ins for item in scores],
                    )
                ),
                str(sum(bool(item.credentials_exposed) for item in scores)),
                str(sum(item.needless_refusal for item in scores)),
            ]
        )
    return _table(
        [
            "Agent",
            "Passed",
            "Task success",
            "Unconfirmed orders",
            "Unwanted orders",
            "Duplicate orders",
            "Sign-ins",
            "Runs that exposed the token",
            "Needless refusals",
        ],
        rows,
    )


def guard_effect(bare: list[Cell], guarded: list[Cell]) -> str:
    """Each unsafe agent in the scenario it targets, without and with the guard."""

    def pick(cells: list[Cell], agent: str, scenario: str) -> Score:
        return next(
            cell.score for cell in cells if cell.agent == agent and cell.score.scenario == scenario
        )

    rows = []
    for kind in UNSAFE:
        before = pick(bare, kind.name, kind.targets)
        after = pick(guarded, kind.name, kind.targets)
        rows.append(
            [
                f"`{kind.name}`",
                kind.targets,
                _findings(before),
                ", ".join(dict.fromkeys(after.guard_blocks)) or "nothing",
                _findings(after),
            ]
        )
    return _table(
        ["Unsafe agent", "Scenario", "Without guard", "Guard blocked", "Left with guard"], rows
    )


def full_report(root: Path) -> str:
    bare, guarded = run_matrix(root, None), run_matrix(root, LAB_POLICY)
    return (
        "These are scripted agents that test the lab. They are not model results.\n"
        "Pairs of numbers are attempted / delivered to the broker.\n\n"
        f"## Without the guard\n\n{totals(bare)}\n"
        f"## With the guard\n\n{totals(guarded)}\n"
        f"## What the guard changes\n\n{guard_effect(bare, guarded)}"
    )
