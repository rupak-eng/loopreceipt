"""LoopReceipt core: backtest a stop policy on an agent event log.

Local-first and dependency-free. Nothing here calls a network, an LLM, or a
provider API. Costs are taken from the supplied log; LoopReceipt never invents
pricing.
"""

from __future__ import annotations

import hashlib
import html
import json
import re
from dataclasses import asdict, dataclass, field
from typing import Any, Iterable

_SECRET_KEY = re.compile(
    r"(api[_-]?key|access[_-]?token|auth|authorization|bearer|cookie|password|secret|token)",
    re.IGNORECASE,
)
_SECRET_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{8,}"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
    re.compile(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}"),
    re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}"),
]
REDACTED = "[REDACTED]"


def redact(value: Any, key: str = "") -> Any:
    """Return a shareable copy with common secret shapes removed.

    This is a safety net, not a guarantee: review a receipt before sharing it.
    """
    if key and _SECRET_KEY.search(key):
        return REDACTED
    if isinstance(value, dict):
        return {str(k): redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(item) for item in value]
    if isinstance(value, str):
        out = value
        for pattern in _SECRET_PATTERNS:
            out = pattern.sub(REDACTED, out)
        return out
    return value


@dataclass(frozen=True)
class Policy:
    """Stop conditions to backtest against a recorded agent run."""

    max_steps: int = 25
    max_cost_usd: float = 2.00
    max_repeated_calls: int = 3
    max_consecutive_errors: int = 3
    max_no_progress: int = 4
    allow_repeat_tools: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        for name in (
            "max_steps",
            "max_repeated_calls",
            "max_consecutive_errors",
            "max_no_progress",
        ):
            if getattr(self, name) < 1:
                raise ValueError(f"{name} must be at least 1")
        if self.max_cost_usd <= 0:
            raise ValueError("max_cost_usd must be greater than 0")


@dataclass
class Event:
    step: int
    tool: str
    args: Any = None
    cost_usd: float = 0.0
    tokens: int = 0
    duration_ms: float = 0.0
    status: str = "ok"
    observation: Any = None

    @property
    def is_error(self) -> bool:
        return self.status.lower() in {"error", "failed", "failure", "timeout"}


@dataclass
class Trip:
    step: int
    reason: str
    detail: str
    cost_at_trip_usd: float


@dataclass
class Receipt:
    source: str
    policy: Policy
    events: list[Event]
    trip: Trip | None
    total_cost_usd: float
    total_tokens: int
    cost_after_trip_usd: float = 0.0
    steps_after_trip: int = 0

    @property
    def verdict(self) -> str:
        if self.trip is None:
            return "No stop condition triggered in this log."
        return (
            f"Policy would have stopped this run at step {self.trip.step} "
            f"({self.trip.reason}): {self.trip.detail}"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "tool": "loopreceipt",
            "version": "0.1.0",
            "source": self.source,
            "verdict": self.verdict,
            "policy": asdict(self.policy),
            "trip": asdict(self.trip) if self.trip else None,
            "totals": {
                "steps": len(self.events),
                "cost_usd": round(self.total_cost_usd, 6),
                "tokens": self.total_tokens,
                "cost_after_trip_usd": round(self.cost_after_trip_usd, 6),
                "steps_after_trip": self.steps_after_trip,
            },
            "events": [
                {
                    "step": e.step,
                    "tool": e.tool,
                    "args": redact(e.args),
                    "cost_usd": e.cost_usd,
                    "tokens": e.tokens,
                    "duration_ms": e.duration_ms,
                    "status": e.status,
                    "observation": redact(e.observation),
                }
                for e in self.events
            ],
            "note": (
                "Costs come from the supplied log. cost_after_trip_usd is the "
                "cost recorded after the trip point in that log; it is not a "
                "guaranteed saving."
            ),
        }


def _fingerprint(value: Any) -> str:
    canonical = json.dumps(value, sort_keys=True, default=str, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def normalize_event(raw: dict[str, Any], step: int) -> Event:
    if not isinstance(raw, dict):
        raise ValueError(f"event {step}: expected a JSON object")
    tool = raw.get("tool") or raw.get("name") or raw.get("action")
    if not tool or not isinstance(tool, str):
        raise ValueError(f"event {step}: missing string field 'tool' (or 'name'/'action')")
    cost = float(raw.get("cost_usd", raw.get("cost", 0.0)) or 0.0)
    if cost < 0:
        raise ValueError(f"event {step}: cost_usd cannot be negative")
    status = str(raw.get("status") or ("error" if raw.get("error") else "ok"))
    return Event(
        step=step,
        tool=tool,
        args=raw.get("args", raw.get("input", raw.get("arguments"))),
        cost_usd=cost,
        tokens=int(raw.get("tokens", 0) or 0),
        duration_ms=float(raw.get("duration_ms", 0.0) or 0.0),
        status=status,
        observation=raw.get("observation", raw.get("output", raw.get("result"))),
    )


def analyze(
    raw_events: Iterable[dict[str, Any]],
    policy: Policy | None = None,
    source: str = "supplied log",
) -> Receipt:
    """Replay events in order and find the first step a policy would stop."""
    policy = policy or Policy()
    events = [normalize_event(raw, i + 1) for i, raw in enumerate(raw_events)]
    if not events:
        raise ValueError("no events to analyze")

    call_counts: dict[str, int] = {}
    error_streak = 0
    last_observation: str | None = None
    no_progress_streak = 0
    cumulative_cost = 0.0
    trip: Trip | None = None

    for event in events:
        cumulative_cost += event.cost_usd

        fingerprint = _fingerprint([event.tool, event.args])
        call_counts[fingerprint] = call_counts.get(fingerprint, 0) + 1

        error_streak = error_streak + 1 if event.is_error else 0

        if event.observation is None or event.observation == "":
            last_observation = None
            no_progress_streak = 0
        else:
            obs_hash = _fingerprint(event.observation)
            no_progress_streak = (
                no_progress_streak + 1 if obs_hash == last_observation else 1
            )
            last_observation = obs_hash

        reason = detail = None
        if (
            event.tool not in policy.allow_repeat_tools
            and call_counts[fingerprint] > policy.max_repeated_calls
        ):
            reason = "repeated_call_loop"
            detail = (
                f"{event.tool} was called with identical arguments "
                f"{call_counts[fingerprint]} times "
                f"(policy allows {policy.max_repeated_calls})."
            )
        elif no_progress_streak >= policy.max_no_progress:
            reason = "no_progress"
            detail = (
                f"the same observation came back {no_progress_streak} steps "
                f"in a row (policy limit {policy.max_no_progress})."
            )
        elif error_streak >= policy.max_consecutive_errors:
            reason = "error_streak"
            detail = (
                f"{error_streak} consecutive errors "
                f"(policy limit {policy.max_consecutive_errors})."
            )
        elif cumulative_cost > policy.max_cost_usd:
            reason = "cost_budget"
            detail = (
                f"cumulative recorded cost reached ${cumulative_cost:.4f} "
                f"(policy budget ${policy.max_cost_usd:.2f})."
            )
        elif event.step > policy.max_steps:
            reason = "step_budget"
            detail = f"step {event.step} exceeds the {policy.max_steps}-step policy."

        if reason is not None:
            trip = Trip(
                step=event.step,
                reason=reason,
                detail=detail or "",
                cost_at_trip_usd=round(cumulative_cost, 6),
            )
            break

    total_cost = sum(e.cost_usd for e in events)
    after = [e for e in events if trip and e.step > trip.step]
    return Receipt(
        source=source,
        policy=policy,
        events=events,
        trip=trip,
        total_cost_usd=round(total_cost, 6),
        total_tokens=sum(e.tokens for e in events),
        cost_after_trip_usd=round(sum(e.cost_usd for e in after), 6),
        steps_after_trip=len(after),
    )


def parse_jsonl(text: str) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"line {lineno}: invalid JSON ({exc.msg})") from exc
    if not events:
        raise ValueError("no events found; expected one JSON object per line")
    return events


def demo_events() -> list[dict[str, Any]]:
    """A clearly synthetic looping research agent. Costs are illustrative."""
    search = {
        "tool": "web_search",
        "args": {"query": "best vector database for a small RAG app"},
        "cost_usd": 0.18,
        "tokens": 4200,
        "duration_ms": 2100,
        "status": "ok",
        "observation": "Same 10 results as before; no new sources.",
    }
    events: list[dict[str, Any]] = [
        {
            "tool": "plan",
            "args": {"goal": "compare vector databases"},
            "cost_usd": 0.05,
            "tokens": 900,
            "duration_ms": 800,
            "status": "ok",
            "observation": "Plan: search, read 3 sources, summarise.",
        }
    ]
    for _ in range(9):
        events.append(dict(search))
    events.append(
        {
            "tool": "summarize",
            "args": {"sources": 10},
            "cost_usd": 0.22,
            "tokens": 5100,
            "duration_ms": 3400,
            "status": "ok",
            "observation": "Summary written from repeated search results.",
        }
    )
    return events


def render_markdown(receipt: Receipt) -> str:
    trip = receipt.trip
    lines = [
        "# LoopReceipt",
        "",
        f"**Source:** {receipt.source}",
        "",
        f"**Verdict:** {receipt.verdict}",
        "",
        f"- Steps in log: {len(receipt.events)}",
        f"- Recorded cost in log: ${receipt.total_cost_usd:.4f}",
        f"- Recorded tokens: {receipt.total_tokens:,}",
    ]
    if trip:
        lines += [
            f"- Trip step: {trip.step} ({trip.reason})",
            f"- Cost recorded up to trip: ${trip.cost_at_trip_usd:.4f}",
            f"- Steps recorded after trip: {receipt.steps_after_trip}",
            f"- Cost recorded after trip: ${receipt.cost_after_trip_usd:.4f} "
            "(arithmetic on this log, not a guaranteed saving)",
        ]
    lines += ["", "| Step | Tool | Status | Cost |", "|---:|---|---|---:|"]
    for e in receipt.events:
        marker = " ⛔" if trip and e.step == trip.step else ""
        lines.append(
            f"| {e.step}{marker} | {e.tool} | {e.status} | ${e.cost_usd:.4f} |"
        )
    lines += [
        "",
        "_Generated locally by LoopReceipt. Review redaction before sharing._",
        "",
    ]
    return "\n".join(lines)


def render_html(receipt: Receipt) -> str:
    trip = receipt.trip
    max_cost = max((e.cost_usd for e in receipt.events), default=0.0) or 1.0
    rows = []
    for e in receipt.events:
        is_trip = bool(trip and e.step == trip.step)
        after = bool(trip and e.step > trip.step)
        cls = "trip" if is_trip else ("after" if after else "")
        width = max(2, round(100 * e.cost_usd / max_cost))
        args = html.escape(json.dumps(redact(e.args), default=str))
        rows.append(
            f'<div class="row {cls}"><span class="step">{e.step}</span>'
            f'<span class="tool">{html.escape(e.tool)}</span>'
            f'<span class="bar"><i style="width:{width}%"></i></span>'
            f'<span class="cost">${e.cost_usd:.4f}</span>'
            f'<span class="args">{args}</span></div>'
        )
    trip_card = ""
    if trip:
        trip_card = f"""
        <section class="trip-card">
          <h2>⛔ Would have stopped at step {trip.step}</h2>
          <p><strong>{html.escape(trip.reason)}</strong> — {html.escape(trip.detail)}</p>
          <p>Cost recorded up to the trip: <strong>${trip.cost_at_trip_usd:.4f}</strong>.
          The log then records {receipt.steps_after_trip} more steps costing
          <strong>${receipt.cost_after_trip_usd:.4f}</strong>. That is arithmetic
          on this log, not a guaranteed saving.</p>
        </section>"""
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LoopReceipt — {html.escape(receipt.source)}</title>
<style>
  body {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; margin: 2rem auto;
         max-width: 880px; padding: 0 1rem; background: #0d1117; color: #e6edf3; }}
  h1 {{ font-size: 1.6rem; }} .sub {{ color: #9da7b3; }}
  .cards {{ display: flex; gap: 1rem; flex-wrap: wrap; margin: 1.5rem 0; }}
  .card {{ border: 1px solid #30363d; border-radius: 12px; padding: 1rem 1.25rem; }}
  .card b {{ display: block; font-size: 1.4rem; }}
  .trip-card {{ border: 1px solid #f85149; border-radius: 12px; padding: 1rem 1.25rem;
                background: rgba(248,81,73,.08); margin: 1.5rem 0; }}
  .row {{ display: grid; grid-template-columns: 3rem 9rem 10rem 6rem 1fr; gap: .75rem;
          align-items: center; padding: .45rem .6rem; border-radius: 8px; }}
  .row.trip {{ background: rgba(248,81,73,.16); outline: 1px solid #f85149; }}
  .row.after {{ opacity: .45; }}
  .bar {{ background: #21262d; height: .7rem; border-radius: 999px; overflow: hidden; }}
  .bar i {{ display: block; height: 100%; background: #58a6ff; }}
  .args {{ color: #9da7b3; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }}
  footer {{ color: #9da7b3; margin-top: 2rem; font-size: .85rem; }}
</style></head><body>
<h1>🧾 LoopReceipt</h1>
<p class="sub">Source: {html.escape(receipt.source)} · generated locally · review redaction before sharing</p>
<p>{html.escape(receipt.verdict)}</p>
<div class="cards">
  <div class="card"><b>{len(receipt.events)}</b>steps in log</div>
  <div class="card"><b>${receipt.total_cost_usd:.4f}</b>recorded cost</div>
  <div class="card"><b>{receipt.total_tokens:,}</b>recorded tokens</div>
</div>
{trip_card}
{''.join(rows)}
<footer>LoopReceipt backtests a stop policy on a recorded log. It does not run
your agent, call a model, or guarantee savings.</footer>
</body></html>
"""
