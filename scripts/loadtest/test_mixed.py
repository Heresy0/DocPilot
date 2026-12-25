"""Offline checks for the same retry budget and reporting as the live lab."""

import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, call, patch
from uuid import uuid4

import async_benchmark as benchmark
import async_client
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
            "uploads/synthetic-session/dispatch", [429, 429, 202]
        )
        self.assertEqual(sleeps, [call(2), call(4)])
        for row, wait in zip(trace, [2, 4, 0], strict=True):
            row.update(wait=wait, elapsed=0.01)
        summary = attempt_summary([{"attempt_trace": trace}], 60)["phases"]["dispatch"]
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
            ("uploads/synthetic-session/submit", 429),
            ("uploads/synthetic-session/dispatch", 503),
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
                session, "uploads/synthetic-session/dispatch", "POST", [], trace=trace
            )
        self.assertEqual(session.request.call_count, 1)
        self.assertEqual(trace[0]["status"], "timeout")

    def test_only_selected_revisions_are_authorized_and_dispatched(self):
        batch_id, upload_id = str(uuid4()), str(uuid4())
        row = {"upload_id": upload_id, "revision": 2, "spec": {"sha256": "a" * 64}}
        batch = {"id": batch_id, "digest": "b" * 64, "items": [{}, row]}
        grant = {"upload_id": upload_id, "delegation_id": str(uuid4())}
        queued = {"items": [{"registration": "queued"}]}
        with patch.object(
            async_client, "call", side_effect=[{"items": [grant]}, queued]
        ) as http:
            result = async_client.batch_submit(None, batch, [row])
        self.assertEqual(result, queued)
        auth, dispatch = http.call_args_list
        self.assertEqual(auth.args[1:], (f"imports/{batch_id}/delegations", "POST"))
        self.assertEqual(
            auth.kwargs["json"],
            {
                "confirm": True,
                "digest": batch["digest"],
                "items": [{"upload_id": upload_id, "revision": 2, "sha256": "a" * 64}],
            },
        )
        self.assertEqual(dispatch.args[1:], (f"imports/{batch_id}/dispatch", "POST"))
        self.assertEqual(dispatch.kwargs["status"], (202,))
        self.assertEqual(
            dispatch.kwargs["json"],
            {
                "digest": batch["digest"],
                "items": [grant | {"revision": 2}],
            },
        )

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

    def test_interrupted_backlog_reopens_batch_gates(self):
        with (
            patch.object(benchmark, "gate") as gate,
            patch.object(benchmark, "batch_run", side_effect=TimeoutError()),
            self.assertRaises(TimeoutError),
        ):
            benchmark.prepare_backlog("library", None, [])
        self.assertEqual(
            gate.call_args_list,
            [
                call(batch_consume=False, batch_publish=False),
                call(batch_consume=True, batch_publish=True),
            ],
        )

    def test_mismatched_sources_stop_before_login_or_gate_changes(self):
        flow = {
            "document_owner": "go",
            "import_writer": "shared",
            "document_writer": "legacy",
        }
        with (
            patch.object(benchmark, "sql", side_effect=["on", "0"]),
            patch.object(benchmark, "query", return_value=[flow]),
            patch.object(benchmark, "gate") as gate,
            patch.object(benchmark, "token") as login,
        ):
            with self.assertRaises(AssertionError):
                benchmark.run(None, "backlog", 3, 20)
            gate.assert_not_called()
            login.assert_not_called()

    def test_pre_trace_reports_do_not_guess(self):
        self.assertEqual(attempt_summary([{"attempts": [429, 202]}], 60), {})


if __name__ == "__main__":
    unittest.main()
