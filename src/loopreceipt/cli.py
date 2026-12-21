"""Command-line interface: `demo` and `analyze`."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .core import Policy, Receipt, analyze, demo_events, parse_jsonl, render_html, render_markdown


def _policy_from_args(args: argparse.Namespace) -> Policy:
    return Policy(
        max_steps=args.max_steps,
        max_cost_usd=args.max_cost,
        max_repeated_calls=args.max_repeats,
        max_consecutive_errors=args.max_errors,
        max_no_progress=args.max_no_progress,
        allow_repeat_tools=tuple(args.allow_repeat or ()),
    )


def _print_summary(receipt: Receipt) -> None:
    print("LoopReceipt")
    print(f"Source: {receipt.source}")
    print(f"Verdict: {receipt.verdict}")
    print(
        f"Log: {len(receipt.events)} steps, "
        f"${receipt.total_cost_usd:.4f} recorded cost, "
        f"{receipt.total_tokens:,} recorded tokens"
    )
    if receipt.trip:
        print(
            f"After the trip point the log records {receipt.steps_after_trip} "
            f"more steps costing ${receipt.cost_after_trip_usd:.4f} "
            "(arithmetic on this log, not a guaranteed saving)."
        )


def _write_outputs(receipt: Receipt, out_dir: Path) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "receipt.html").write_text(render_html(receipt), encoding="utf-8")
    (out_dir / "receipt.md").write_text(render_markdown(receipt), encoding="utf-8")
    (out_dir / "receipt.json").write_text(
        json.dumps(receipt.to_dict(), indent=2) + "\n", encoding="utf-8"
    )
    print(f"Wrote {out_dir / 'receipt.html'}")
    print(f"Wrote {out_dir / 'receipt.md'}")
    print(f"Wrote {out_dir / 'receipt.json'}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="loopreceipt",
        description="Backtest a stop policy on an agent log and print a failure receipt.",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    def add_policy_flags(p: argparse.ArgumentParser) -> None:
        p.add_argument("--max-steps", type=int, default=25)
        p.add_argument("--max-cost", type=float, default=2.00, help="USD budget")
        p.add_argument("--max-repeats", type=int, default=3,
                       help="identical tool calls allowed before tripping")
        p.add_argument("--max-errors", type=int, default=3,
                       help="consecutive errors before tripping")
        p.add_argument("--max-no-progress", type=int, default=4,
                       help="identical observations in a row before tripping")
        p.add_argument("--allow-repeat", action="append", metavar="TOOL",
                       help="tool exempt from the repeated-call rule (repeatable)")
        p.add_argument("--out-dir", type=Path, default=None,
                       help="also write receipt.html/.md/.json here")
        p.add_argument("--fail-on-trip", action="store_true",
                       help="exit 2 if the policy would have stopped the run (CI gate)")

    demo = sub.add_parser("demo", help="run the synthetic looping-agent demo")
    add_policy_flags(demo)

    analyze_cmd = sub.add_parser("analyze", help="analyze a JSONL agent log")
    analyze_cmd.add_argument("file", type=Path, help="one JSON object per line")
    add_policy_flags(analyze_cmd)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        policy = _policy_from_args(args)
        if args.command == "demo":
            receipt = analyze(
                demo_events(),
                policy,
                source="synthetic demo log (illustrative costs, not a real run)",
            )
        else:
            text = args.file.read_text(encoding="utf-8")
            receipt = analyze(parse_jsonl(text), policy, source=str(args.file))
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    _print_summary(receipt)
    if args.out_dir:
        _write_outputs(receipt, args.out_dir)
    if args.fail_on_trip and receipt.trip:
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
