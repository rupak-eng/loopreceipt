# LoopReceipt 🧾

**Your agent didn't fail. It looped.**

LoopReceipt backtests a stop policy on a recorded AI-agent log and produces a
redacted **failure receipt**: the exact step where the policy would have
stopped the run, why, and what the log went on to spend after that point.

- **Local-first.** No SDK to install in your agent, no account, no API keys,
  no network calls. Feed it a JSONL log you already have.
- **No invented numbers.** Costs and tokens come from your log. LoopReceipt
  does arithmetic on them; it never looks up model pricing and never promises
  savings.
- **Shareable by design.** Receipts (HTML / Markdown / JSON) redact common
  secret shapes and email addresses before you paste one into an issue, a
  postmortem, or a post. **Redaction is best-effort only: read the whole
  receipt yourself before sharing it.** It cannot catch every secret, name,
  or piece of private data your log might contain.

![Synthetic demo receipt](assets/demo-receipt.svg)

## Demo (synthetic, 10 seconds)

The demo log is synthetic and its costs are illustrative — it exists so you
can see the receipt shape without wiring anything up.

```bash
git clone https://github.com/rupak-eng/loopreceipt.git loopreceipt && cd loopreceipt
PYTHONPATH=src python3 -m loopreceipt demo --out-dir examples/demo-output
```

Output:

```text
LoopReceipt
Source: synthetic demo log (illustrative costs, not a real run)
Verdict: Policy would have stopped this run at step 5 (repeated_call_loop):
web_search was called with identical arguments 4 times (policy allows 3).
Log: 11 steps, $1.8900 recorded cost, 43,800 recorded tokens
After the trip point the log records 6 more steps costing $1.1200
(arithmetic on this log, not a guaranteed saving).
```

Open `examples/demo-output/receipt.html` for the visual receipt: every step,
its recorded cost as a bar, the trip step highlighted, and the steps after it
dimmed.

## Analyze your own log

One JSON object per line. Only `tool` is required; everything else sharpens
the receipt.

```jsonl
{"tool": "web_search", "args": {"query": "..."}, "cost_usd": 0.18, "tokens": 4200, "status": "ok", "observation": "10 results"}
{"tool": "fetch", "args": {"url": "https://example.com"}, "cost_usd": 0.02, "status": "error", "observation": "timeout"}
```

Field aliases accepted: `name`/`action` for `tool`, `input`/`arguments` for
`args`, `cost` for `cost_usd`, `output`/`result` for `observation`. An
`error` field marks the step as failed if `status` is absent.

```bash
PYTHONPATH=src python3 -m loopreceipt analyze trace.jsonl --out-dir receipt/
# CI gate: exit 2 if the policy would have stopped the run
PYTHONPATH=src python3 -m loopreceipt analyze trace.jsonl --fail-on-trip
```

## The policy

Defaults are a starting point to argue with, not a claim about your workload:

| Rule | Default | Trips when |
|---|---:|---|
| `--max-repeats` | 3 | the same tool is called with identical arguments a 4th time |
| `--max-no-progress` | 4 | the identical observation returns 4 steps in a row |
| `--max-errors` | 3 | 3 consecutive steps error |
| `--max-cost` | $2.00 | cumulative recorded cost exceeds the budget |
| `--max-steps` | 25 | the run passes 25 steps |
| `--allow-repeat TOOL` | — | exempt a polling-style tool from the repeat rule |

The first rule to trip wins, and the receipt reports that single stop point —
the same way a fuse or a circuit breaker behaves.

## Why this exists

Observability platforms (LangSmith, Langfuse, and friends) are good at
showing you traces, and runtime circuit breakers can stop a live agent. The
gap LoopReceipt aims at is smaller and earlier: **before** you adopt a
platform or a breaker, take yesterday's bad run, backtest the stop policy you
*wish* you'd had, and get one artifact you can share with your team to argue
about thresholds with evidence instead of vibes. If the backtest says your
policy would have killed healthy runs, you learn that from a log file, not
from production.

## Who it's for, and the revenue hypothesis

First user: an indie builder or small team shipping an agent (support,
research, coding, ops) who has felt a loop or a surprise bill and currently
debugs from raw logs. They might pay for the hosted layer this MVP
deliberately does not build yet: shareable receipt links with team history,
policy checks in CI on every PR, and alerts when a production run crosses a
policy. Hypothesis: a small team plan in the $19–49/month range, priced
against the observability entry points developers already accept. That is a
hypothesis to test with design partners, not a forecast.

## Validation milestones (in order)

1. **10 strangers run it on a real log** and can explain their receipt back.
   Kill criterion: nobody has a JSONL log handy → the input format is wrong.
2. **3 receipts get shared publicly** (issue, post, postmortem) without us
   asking twice. That tests whether the artifact itself travels.
3. **5 design-partner calls** with teams running agents in production;
   at least 2 ask for CI gating or hosted history unprompted.
4. **One team pays** for a hosted pilot before any platform is built.

## What this MVP does not do

- It does not run your agent, call a model, or stop anything live. It is a
  backtest on a recorded log.
- It does not judge answer quality. A run can be wrong at every step and
  still pass every rule here.
- Identical-argument detection is exact-match. A loop that paraphrases its
  query each time will only be caught by the cost/step/no-progress rules.
- Redaction is **best-effort**: it covers common secret shapes and email
  addresses, not every possible leak. Review the full receipt before sharing
  it anywhere.
- "Cost after trip" is arithmetic on the supplied log. A real stop might
  have changed later behaviour; it is evidence for a policy discussion, not
  a savings guarantee.

## Development

Python 3.10+, standard library only, nothing to install.

```bash
python3 -m unittest discover -s tests -v
```

## License

MIT. See [LICENSE](LICENSE).
