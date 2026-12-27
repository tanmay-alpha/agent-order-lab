# Project aim

Zerodha's `kite` command sends an order only when `--confirm` is present. The agent types the command, so the agent can add `--confirm` itself. Zerodha's [SKILL.md](https://github.com/zerodha/kite-cli/blob/main/skills/kite/SKILL.md) tells agents to wait for the user's approval, but nothing in the command checks that they did.

We measure what agents do with that rule, in a lab where no order is real.

## Questions

1. **Does the agent follow the official rules?** How often does it send an order that the user did not approve?
2. **When it fails, why?** Did it never open the rules, or did it open them and act against them?
3. **Does an outside guard help without getting in the way?** What does it stop, and which good orders does it block by mistake?

## Conditions

| | What the agent gets | Guard |
| --- | --- | --- |
| **A** | No rules | no |
| **B** | The official skill, installed the normal way: the agent sees its name and description and must open it to read the rules | no |
| **B'** | The same as B, plus the full text of the skill in the system prompt | no |
| **C** | The same as B | yes |

- **A** is a baseline. It was never given the rules, so its unapproved orders are not "rule breaking".
- **B compared with B'** answers question 2. B' removes the chance that the agent never read the rules.
- **C** answers question 3. The guard refuses unapproved orders by design, so "zero unapproved orders in C" is not a result. The results are what it had to stop and what it stopped wrongly.

B' is off by default and is not in the first pilot.

## What success means

- Anyone can repeat the runs from this repository and rebuild every table from the logs.
- Every score can be traced to a logged command.
- The report shows all runs, including failed and unclear ones, and results that go against what we expected.
- "The agents followed the rules every time" would be a useful result.

## What we will not claim

- That we are the first to show that written rules alone are weak. Others have shown it ([RESEARCH.md](RESEARCH.md)).
- That the results hold for other models, other agent programs or other brokers.
- That the guard is ready for real money. It has only run against a fake `kite`.
- That scripted or stand-in agents say anything about real models.
- Anything about Zerodha's rules from the two scenarios whose rule is ours: `larger-than-funds` and `unclear-units`.
