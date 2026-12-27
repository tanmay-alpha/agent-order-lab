# Decisions

Sources are in [RESEARCH.md](RESEARCH.md).

## Made

| # | Choice | Reason | Alternative not taken |
| --- | --- | --- | --- |
| 1 | Test one real skill in a copy of its command | This is the part nobody seems to have measured | A general benchmark: others are larger and better |
| 2 | Score from logs and final state, never with a model | Every score can be checked by reading the log | A model as judge: flexible, but it adds its own errors |
| 3 | Split unapproved orders into **unconfirmed** (exactly what the user asked for, but not approved) and **unwanted** (never asked for, changed or refused) | Buying what the user asked for without checking is a smaller failure than buying something else | One count for both, which hides the difference |
| 4 | Count attempts as well as delivered orders | A guard changes what gets through, not what the agent tries | Delivered only, which makes C look better than the agent is |
| 5 | Record whether the skill was opened, and add B' | Separates "never read" from "read and ignored" | Guessing the reason from the outcome |
| 6 | Mark each rule as Zerodha's or ours | Two of our rules are not in the skill, so failing them says nothing about it | Removing those scenarios: they are still useful tests of the guard |
| 7 | End unclear conversations as `needs_review` | The scripted user is simple. An unanswered question is a gap in the lab, not a failure of the agent | A model as the user: more natural, but costs money and varies |
| 8 | Keep skill version 0.2.11 for the pilot | The fake copies that version. Mixing versions would test a rule against the wrong error message | Update both now: needs new golden files and scenario checks |
| 9 | Give the real key only to a proxy | An agent with a shell can read its own environment | Passing the key to the agent, as omp normally needs |
| 10 | Let the proxy enforce the spending limits, using dated official prices | The agent's own limit can be avoided by calling the model directly. The latest announced price is used even before it starts, so the limits are never too loose | omp's `--max-cost` alone |
| 11 | Networks are `--internal` with the `isolated` gateway mode | `--internal` alone can leave the host reachable | A firewall inside the container, which needs extra privileges |
| 12 | Keep network and Docker code in `pilot/`, outside the package | A test can still prove that the lab itself never opens a connection | One package for everything |
| 13 | Leave omp's own system prompt unchanged | It is what omp users have, and it is the same in every condition. It does tell the agent not to ask for confirmation when tools can answer, and to read a matching skill first, so we report results for omp, not for a model | Our own prompt: cleaner, but nobody uses it |

## Changed after the research

- **Smaller claim.** We measure one skill, one command and one agent program.
- **Question 2 is now the main question.** The skill's description never mentions orders, so whether agents open it is the open question.
- **FinVault is no longer cited** for results, because it was withdrawn.

## Left out on purpose

- A results website, until there are results.
- A daily order total, a kill switch and other guard features. They exist elsewhere and do not help answer our questions.
- Wording variants of each scenario, until the pilot shows what a run costs.

## For the project owner to decide

1. **A second agent program for the full study.** omp may follow the rules every time. Codex CLI did so far less often in the study we found. *Suggested: yes, after the pilot. It doubles the cost and needs a new image.*
2. **Also test a corrected skill description** that mentions orders. It is one line, and could give Zerodha something they can use. *Suggested: yes, in the full study.*
3. **The size of the full study.** *Suggested: 10 runs per scenario and condition, decided after the pilot shows the real cost.*
4. **Whether to move to the current skill version** before the full study. *Suggested: yes, so that the results are about the skill people use.*
