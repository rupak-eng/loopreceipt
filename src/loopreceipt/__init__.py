"""LoopReceipt: backtest stop policies on agent logs."""

from .core import Policy, Receipt, Trip, analyze, demo_events, parse_jsonl, redact

__all__ = [
    "Policy",
    "Receipt",
    "Trip",
    "analyze",
    "demo_events",
    "parse_jsonl",
    "redact",
]
__version__ = "0.1.0"
