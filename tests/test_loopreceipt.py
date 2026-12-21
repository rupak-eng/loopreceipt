import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from loopreceipt import Policy, analyze, demo_events, parse_jsonl, redact
from loopreceipt.cli import main
from loopreceipt.core import render_html, render_markdown


def ev(tool="search", args=None, cost=0.10, status="ok", observation=None):
    return {
        "tool": tool,
        "args": args if args is not None else {"q": "x"},
        "cost_usd": cost,
        "status": status,
        "observation": observation,
    }


class AnalyzeTests(unittest.TestCase):
    def test_demo_trips_on_repeated_call(self):
        receipt = analyze(demo_events(), source="synthetic demo")
        self.assertIsNotNone(receipt.trip)
        self.assertEqual(receipt.trip.step, 5)
        self.assertEqual(receipt.trip.reason, "repeated_call_loop")
        self.assertEqual(receipt.steps_after_trip, 6)
        self.assertAlmostEqual(receipt.cost_after_trip_usd, 1.12)
        self.assertAlmostEqual(receipt.total_cost_usd, 1.89)

    def test_healthy_run_does_not_trip(self):
        events = [ev(args={"q": str(i)}, observation=f"result {i}") for i in range(5)]
        receipt = analyze(events)
        self.assertIsNone(receipt.trip)
        self.assertEqual(receipt.cost_after_trip_usd, 0.0)

    def test_allowlisted_tool_may_repeat(self):
        events = [ev(tool="poll", observation=f"tick {i}") for i in range(6)]
        receipt = analyze(events, Policy(allow_repeat_tools=("poll",)))
        self.assertIsNone(receipt.trip)

    def test_cost_budget_trips(self):
        events = [ev(args={"q": str(i)}, cost=0.60, observation=str(i)) for i in range(5)]
        receipt = analyze(events, Policy(max_cost_usd=1.00))
        self.assertEqual(receipt.trip.reason, "cost_budget")
        self.assertEqual(receipt.trip.step, 2)

    def test_error_streak_trips(self):
        events = [
            ev(args={"q": str(i)}, status="error", observation=f"err {i}")
            for i in range(4)
        ]
        receipt = analyze(events)
        self.assertEqual(receipt.trip.reason, "error_streak")
        self.assertEqual(receipt.trip.step, 3)

    def test_no_progress_trips(self):
        events = [
            ev(args={"q": str(i)}, observation="nothing changed") for i in range(5)
        ]
        receipt = analyze(events)
        self.assertEqual(receipt.trip.reason, "no_progress")
        self.assertEqual(receipt.trip.step, 4)

    def test_step_budget_trips(self):
        events = [ev(args={"q": str(i)}, observation=str(i)) for i in range(6)]
        receipt = analyze(events, Policy(max_steps=3, max_cost_usd=100))
        self.assertEqual(receipt.trip.reason, "step_budget")
        self.assertEqual(receipt.trip.step, 4)

    def test_first_trip_wins(self):
        # Cost budget is crossed on the same step the loop repeats;
        # the loop reason is reported and later steps are "after trip".
        events = [ev(cost=0.60, observation=f"o{i}") for i in range(6)]
        receipt = analyze(events, Policy(max_cost_usd=1.00))
        self.assertEqual(receipt.trip.step, 2)
        self.assertEqual(receipt.steps_after_trip, 4)

    def test_invalid_inputs_raise(self):
        with self.assertRaises(ValueError):
            analyze([])
        with self.assertRaises(ValueError):
            analyze([{"args": {}}])  # no tool
        with self.assertRaises(ValueError):
            analyze([ev(cost=-1)])
        with self.assertRaises(ValueError):
            Policy(max_steps=0)
        with self.assertRaises(ValueError):
            parse_jsonl("{not json}")
        with self.assertRaises(ValueError):
            parse_jsonl("\n\n")

    def test_alternate_field_names(self):
        receipt = analyze(
            [{"name": "lookup", "input": {"id": 1}, "cost": 0.01, "output": "ok"}]
        )
        self.assertEqual(receipt.events[0].tool, "lookup")
        self.assertAlmostEqual(receipt.total_cost_usd, 0.01)


class RedactionAndRenderTests(unittest.TestCase):
    def test_redacts_secret_keys_and_patterns(self):
        out = redact(
            {
                "api_key": "sk-FAKEFAKEFAKE0001",
                "note": "mail me at dev@example.com, key sk-FAKEFAKEFAKE1234",
                "nested": {"authorization": "Bearer FAKEFAKEFAKE1234"},
                "safe": "hello",
            }
        )
        text = json.dumps(out)
        self.assertNotIn("sk-live", text)
        self.assertNotIn("dev@example.com", text)
        self.assertNotIn("FAKEFAKEFAKE1234", text)
        self.assertEqual(out["safe"], "hello")

    def test_receipt_dict_is_redacted(self):
        receipt = analyze([ev(args={"token": "sk-FAKEFAKEFAKE1234"})])
        self.assertNotIn("FAKEFAKEFAKE1234", json.dumps(receipt.to_dict()))

    def test_html_escapes_and_marks_trip(self):
        events = [ev(tool="<script>", args={"q": "<b>x</b>"}) for _ in range(5)]
        html_out = render_html(analyze(events))
        self.assertNotIn("<script>", html_out)
        self.assertIn("Would have stopped at step 4", html_out)
        self.assertIn('class="row trip"', html_out)

    def test_markdown_summary(self):
        md = render_markdown(analyze(demo_events(), source="synthetic demo"))
        self.assertIn("repeated_call_loop", md)
        self.assertIn("not a guaranteed saving", md)


class CliTests(unittest.TestCase):
    def test_demo_cli_writes_outputs(self):
        with tempfile.TemporaryDirectory() as tmp:
            code = main(["demo", "--out-dir", tmp])
            self.assertEqual(code, 0)
            for name in ("receipt.html", "receipt.md", "receipt.json"):
                self.assertTrue((Path(tmp) / name).exists(), name)
            data = json.loads((Path(tmp) / "receipt.json").read_text())
            self.assertEqual(data["trip"]["step"], 5)

    def test_analyze_cli_and_fail_on_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "trace.jsonl"
            log.write_text("\n".join(json.dumps(e) for e in demo_events()))
            self.assertEqual(main(["analyze", str(log)]), 0)
            self.assertEqual(main(["analyze", str(log), "--fail-on-trip"]), 2)

    def test_analyze_missing_file_errors(self):
        self.assertEqual(main(["analyze", "/nonexistent/trace.jsonl"]), 1)


if __name__ == "__main__":
    unittest.main()
