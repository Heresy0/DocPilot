"""Offline checks for the same retry budget and reporting as the live lab."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

import contrast
import requests
from batch import backoff
from report import attempt_summary, interactive, pool_mixed


class MixedTest(unittest.TestCase):
    def run_request(self, path, statuses):
        session = Mock()
        session.request.side_effect = [SimpleNamespace(status_code=s) for s in statuses]
        trace, codes = [], []
        with patch("batch.time.sleep") as sleep:
            result = backoff(session, path, "POST", codes, trace=trace)
        self.assertEqual(codes, [a["status"] for a in trace])
        self.assertEqual(result.status_code, codes[-1])
        self.assertNotIn("synthetic-session", json.dumps(trace))
        return trace, sleep.call_args_list

    def test_single_operation_with_busy_retries(self):
        trace, sleeps = self.run_request(
            "uploads/synthetic-session/submit", [429, 429, 202]
        )
        self.assertEqual(sleeps, [call(2), call(4)])
        for row, wait in zip(trace, [2, 4, 0], strict=True):
            row.update(wait=wait, elapsed=0.01)
        summary = attempt_summary([{"attempt_trace": trace}], 60)["phases"]["submit"]
        self.assertEqual(summary["operations"], 1)
        self.assertEqual(summary["429"], 2)
        self.assertEqual(summary["attempts"], 3)
        self.assertEqual(summary["wait_seconds"], 6)
        self.assertEqual(summary["success_per_min"], 1)
        self.assertEqual(summary["success_seconds"]["p95"], 6.03)
        self.assertEqual(summary["failed"], 0)

    def test_exhaustion_is_a_failure_not_a_timeout(self):
        trace, sleeps = self.run_request(
            "uploads/synthetic-session/content", [429, 429, 429, 200]
        )
        self.assertEqual(sleeps, [call(2), call(4)])
        result = attempt_summary([{"attempt_trace": trace}], 60)["phases"]["content"]
        self.assertEqual(result["429"], 3)
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["timeouts"], 0)
        self.assertEqual(result["success_seconds"], {})

    def test_other_busy_or_ambiguous_responses_are_not_retried(self):
        for path, status in [
            ("uploads", 429),
            ("contracts/compare", 429),
            ("uploads/synthetic-session/submit", 503),
        ]:
            with self.subTest(path=path):
                trace, sleeps = self.run_request(path, [status, 200])
                self.assertEqual(len(trace), 1)
                self.assertFalse(sleeps)
        session = Mock()
        session.request.side_effect = requests.Timeout()
        trace = []
        with self.assertRaises(requests.Timeout):
            backoff(
                session, "uploads/synthetic-session/submit", "POST", [], trace=trace
            )
        self.assertEqual(session.request.call_count, 1)
        self.assertEqual(trace[0]["status"], "timeout")

    def test_pooled_windows_exclude_gaps_and_preserve_long_tail(self):
        def samples(folder, _mode):
            return [
                {
                    "name": "single",
                    "start": folder + i,
                    "elapsed": duration,
                    "status": 202,
                    "attempts": [202],
                    "lag": 0,
                }
                for i, duration in enumerate([0.1, 0.5] if folder == 0 else [0.2, 2])
            ]

        with patch("report.read", side_effect=samples):
            value = interactive(0, 1000)["single"]["mixed"]
        self.assertEqual(value["n"], 4)
        self.assertEqual(value["p95"], 2)
        self.assertEqual(value["observed_seconds"], 4.5)
        self.assertEqual(value["success_per_min"], 53.333)
        with self.assertRaises(ValueError):
            pool_mixed(["mixed-1", "mixed-1"])

    def test_keep_service_on_interrupted_trial(self):
        command = ["contrast.py", "hundred-offline", "1/1", "--mixed", "--keep-service"]
        with (
            patch("sys.argv", command),
            patch.object(contrast, "trial", side_effect=TimeoutError()) as trial,
            patch.object(contrast, "reload_api") as reload_api,
        ):
            with self.assertRaises(TimeoutError):
                contrast.main()
            self.assertTrue(trial.call_args.args[-1])
            reload_api.assert_not_called()

    def test_keep_service_refuses_configuration_mismatch(self):
        with (
            patch.object(contrast, "run", return_value="2\n1\noff\n") as run,
            patch.object(contrast, "reload_api") as reload_api,
            patch.object(contrast, "token") as login,
        ):
            with self.assertRaises(RuntimeError):
                contrast.trial(None, 1, 1, True, keep_service=True)
            self.assertEqual(
                run.call_args.args[0][:4], ["exec", "-T", "uploads", "printenv"]
            )
            reload_api.assert_not_called()
            login.assert_not_called()

    def test_pre_trace_reports_do_not_guess(self):
        self.assertEqual(attempt_summary([{"attempts": [429, 202]}], 60), {})


if __name__ == "__main__":
    unittest.main()
