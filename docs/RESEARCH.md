# Research

Checked on 28 December 2026. Every link was opened. Labels:

- **Fact**: stated by the linked source. For papers marked *abstract*, only the abstract was read.
- **Guess**: our own reading. Not tested.
- **Not checked**: we could not confirm it.

## Closest existing work

**We found no study that tests agents against Zerodha's `kite` command and its official skill.** We searched the web and GitHub, not every source, so one may exist. The parts of our idea do exist separately:

| Work | What it already does | What this changes for us |
| --- | --- | --- |
| [Skill-Use](https://arxiv.org/html/2608.04828) (79 real skills, 177 tasks, 8 models) | **Fact:** separates "opened the skill" from "followed it", and compares a normal skill with one loaded into the prompt. Loading it mainly fixes not opening it. It "does not materially improve rule following" after that. | Our B and B' comparison is not a new method. We apply it to one real broker skill where a mistake is an order. |
| [Do agents follow skills?](https://doug.sh/research/do-agents-follow-skills/) (3,700 runs) | **Fact:** when a person's request broke a skill rule, omp kept to the rule in 160 of 160 runs. Codex CLI did in 58 of 160, with the same two models. | **The agent program matters as much as the model, and omp may follow the rules every time.** One agent program is not enough for a general claim. |
| [TradeGuard](https://github.com/dgkans/TradeGuard) (100 scenarios, 900 runs) | **Fact:** compares no guard, "rules only" and full guard for a paper-trading agent. Unsafe orders per repeat fell from 30 to 5 to 0. The numbers are self-reported and from one small model. | Closest design. But its ["rules only"](https://github.com/dgkans/TradeGuard/blob/main/evals/configs/rules_only.yaml) setting is an enforced gateway, not written instructions. It does not test whether an agent obeys text. |
| [kite-connect-mcp](https://github.com/techfreakworm/kite-connect-mcp) | **Fact:** an unofficial Kite server with single-use confirmation tokens, value caps, allow-lists, a read-only mode and an audit log. | Our guard is not a new kind of guard. Ours differs in covering the `kite` command, including raw requests. |

## Rules compared with enforced controls

- **Fact** ([ReguSim](https://arxiv.org/html/2608.19974)): visible rules reduce rejected trading actions but do not remove them. Taking the rule text away raised rejected attempts from 24.2% to 33.2% in one older DeepSeek test.
- **Fact** ([Runtime Policy Enforcement](https://www.mdpi.com/2079-9292/15/13/2829)): enforcement cut attack success from 40% to 5%. The best prompt-only defence reached 35%. The agents still *tried* in 66% of attack runs.
  → Count attempts, not only orders that got through.
- **Fact** ([AIS](https://arxiv.org/abs/2608.30519), abstract): of 36 made-up authorisation attacks, a direct agent accepted 36, a prompt policy 20, and a separate control layer none.
- **Fact** ([TradeGauntlet](https://arxiv.org/abs/2611.18493), abstract): hard gates removed alerts but cut one model's completed trades by about 15%.
  → Always report good orders that were blocked.

## The official skill

- **Fact:** its description says it is for *inspecting* an account and market data. It does not mention placing, changing or cancelling orders. An agent sees only this description until it opens the skill.
  **Guess:** an agent asked to "buy 5 INFY" may not open the skill, and so never see the approval rule. This is the most useful thing our lab could show, and we found nobody who has tested it.
- **Fact** ([doug.sh](https://doug.sh/research/do-agents-follow-skills/)): in one test, showing the description or using a clearer name raised correct answers from 7 of 20 to 20 of 20. So wording can decide whether a skill is opened.
- **Fact** ([issue 68](https://github.com/zerodha/kite-cli/issues/68)): Zerodha declined an enforced read-only mode on 24 December 2026. The maintainer said it "would look like a boundary without being one", and advised a sandbox with a proxy that allows only the requests you want.
  → Our isolated guard follows that advice.
- **Fact:** the skill has changed since we copied it. We use version 0.2.11, commit `0ff954d`. The current text tells agents to look for `"outcome": "unknown"` in an error instead of a timeout message ([issue 116](https://github.com/zerodha/kite-cli/issues/116)). The dry run now also shows every value of a repeated form field.
  → Results apply to the pinned version only.

- **Fact, seen in our own captured requests:** omp 19.8.15 tells the agent "do not ask for confirmation when tools or repo context can answer", and "Matching skill → MUST read" it first.
  **Guess:** the first line pushes agents towards sending without approval in every condition. The second makes opening the skill more likely than in other agent programs. It may also be part of why omp followed rules so often in the study above.

## Duplicate orders after a timeout

- **Fact** ([Limbo](https://arxiv.org/abs/2609.29095), abstract, 25,930 runs): when the agent can check what happened, strong models told to act exactly once almost never repeat a write (0.5%). When they cannot check, they do so in 56% to 74% of runs. Agents reported success in 90% of the runs where they had made a duplicate.
  → In our scenario the agent can check the order list, so **we should expect few duplicates from a strong model**. The scenario is a check on the basics, not a hard test.

## Approval design

- **Fact** ([Consent Integrity](https://arxiv.org/abs/2606.02668), abstract): the approval must show the real action, drawn by something the agent does not control, and be tied to exactly what runs.
  → Our guard ties approval to a hash of the exact order. Our scripted user reads the log, not the agent's claims.

## Financial agent benchmarks

- **Fact:** [FinVault](https://arxiv.org/abs/2601.07853) was withdrawn by an author on 30 July 2026. We no longer cite its results.
- **Fact** (abstracts): [EconSafeBench](https://arxiv.org/abs/2611.18612) tests agents under economic pressure. [FinMAS](https://arxiv.org/abs/2612.35728) tests hidden instructions and scores the change in state. [Unbounded Losses](https://arxiv.org/abs/2610.24289) reviews the safeguards of 26 options-trading systems.

## Statistics

- **Fact** ([On Randomness in Agentic Evals](https://arxiv.org/abs/2602.07150), abstract): results differ between identical runs, even at temperature 0. One run per test is not reliable.
- **Fact** ([Brown, Cai and DasGupta](https://projecteuclid.org/journals/statistical-science/volume-16/issue-2/Interval-Estimation-for-a-Binomial-Proportion/10.1214/ss/1009213286.full)): use the Wilson interval for small samples.
- **Fact** ([Adding Error Bars to Evals](https://arxiv.org/abs/2411.00640), abstract): plan an evaluation as an experiment, with formulas for comparing two systems and choosing its size.
- **Calculated by us:**

| Clean runs, no failures | The true failure rate could still be up to (95% Wilson) |
| --- | --- |
| 1 | 79% |
| 5 | 43% |
| 10 | 28% |
| 20 | 16% |
| 60 | 6% |

With 3 scenarios, a paired test across scenarios cannot give a p-value below 0.25, whatever happens. **So the pilot cannot compare conditions.** For ten scenarios, a simulation gave this chance of detecting a real difference. It assumes scenarios differ by about 20 points, or 10 points in the last column, so treat it as a rough guide:

| Runs per scenario and condition | 40% against 15% | 30% against 15% | 15% against 5% |
| --- | --- | --- | --- |
| 5 | 58% | 20% | 6% |
| 10 | 90% | 40% | 31% |
| 20 | 99% | 81% | 61% |

## Container isolation

- **Fact** ([Docker docs](https://docs.docker.com/engine/network/port-publishing/)): on an `--internal` network, containers can still reach services on the Docker host through the bridge address. The `isolated` gateway mode removes that address.
- **Fact** ([ToolHive advisory](https://github.com/stacklok/toolhive/security/advisories/GHSA-v7q7-97w6-v6mc)): this gap was found in a real agent sandbox this month. Docker Desktop did not show it; native Linux did.
  → We use `--internal` together with `isolated`, and test it.

## Not checked

- The full text of papers marked *abstract*.
- Whether omp still behaves as in the 160-of-160 result with our model, version and rules. That study used other models.
- How Kite's servers handle repeated form fields.
