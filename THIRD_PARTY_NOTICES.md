# Third-party notices

## Flight-Agent-Evaluator

- Source: https://github.com/tanmay-alpha/Flight-Agent-Evaluator, version 0.4.0, commit `1dff056`
- Copyright (c) 2026 Tanmay Mangal
- License: MIT, in [third_party/LICENSE.Flight-Agent-Evaluator](third_party/LICENSE.Flight-Agent-Evaluator)

| File here | Original | Change |
| --- | --- | --- |
| `src/agent_order_lab/canonical.py` | `canonical.py` | none, apart from the notice and formatting |
| `src/agent_order_lab/strict_json.py` | `strict_json.py` | none, apart from the notice and formatting |
| `src/agent_order_lab/journal.py` | `recording/journal.py` | adapted: file-based, smaller entries |
| `src/agent_order_lab/guard/approvals.py` | `environment/approvals.py` | adapted: the idea of binding an approval to a request hash; signing, one-time use and storage are new |

## kite-cli

- Source: https://github.com/zerodha/kite-cli, version 0.2.11, commit `0ff954d`
- Copyright (c) 2026 Zerodha Technology Pvt. Ltd.
- License: MIT, in [third_party/LICENSE.kite-cli](third_party/LICENSE.kite-cli)

| File here | Original | Change |
| --- | --- | --- |
| `src/agent_order_lab/resources/SKILL.md` | `skills/kite/SKILL.md` | none |
| `src/agent_order_lab/resources/CLI_REFERENCE.md` | `docs/CLI_REFERENCE.md` | none |
| `tests/fixtures/kite_cli/*` | `tests/fixtures/cli-output/*` | none |

The fake command is written from scratch in Python. Its messages and table layout follow kite-cli's documentation, source and golden files.
