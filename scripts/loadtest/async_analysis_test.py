"""Offline timing regression. The two clocks must never hide a retry."""

import unittest

from async_benchmark import calibrate_row, percentiles
from async_report import time_before_queue


def observation(offsets, stamps):
    return {
        "ok": True,
        "start": 100.0,
        "elapsed": 0.18,
        "dispatch_response": 0.09,
        "trace": [
            {"phase": "content", "elapsed": 0.02, "wait": 0.0, "status": 200},
            {"phase": "dispatch", "elapsed": 0.01, "wait": 0.03, "status": 429},
            {"phase": "dispatch", "elapsed": 0.02, "wait": 0.0, "status": 202},
        ],
        "clock_before": {"offset": offsets[0], "rtt": 0.001},
        "clock_after": {"offset": offsets[1], "rtt": 0.001},
        "db": dict(zip(("queued", "claimed", "registered"), stamps, strict=True)),
    }


class Measurements(unittest.TestCase):
    def test_stable_offset(self):
        r = observation((2, 2), (102.07, 102.08, 102.12))
        calibrate_row(r)
        self.assertEqual(r["calibration"], "midpoint")
        self.assertAlmostEqual(r["registration"], 0.12)
        self.assertAlmostEqual(r["queue_wait"], 0.01)
        self.assertAlmostEqual(r["execution"], 0.04)
        self.assertAlmostEqual(time_before_queue(r), 0.07)

    def test_jump_after_claim(self):
        r = observation((2, 1), (102.07, 102.08, 101.12))
        calibrate_row(r)
        self.assertLess(r["uncorrected"], 0)
        self.assertEqual(r["calibration"], "clock_step")
        self.assertAlmostEqual(r["registration"], 0.12)
        self.assertAlmostEqual(r["execution"], 0.04)
        self.assertAlmostEqual(time_before_queue(r), 0.07)
        self.assertAlmostEqual(r["registration_lower"], 0.06)
        self.assertAlmostEqual(r["registration_upper"], 0.18)

    def test_unsolved_clock_order_kept(self):
        r = observation((2, 1), (102.07, 101.08, 102.12))
        calibrate_row(r)
        self.assertEqual(r["calibration"], "observed_bound")
        self.assertEqual(r["registration"], r["elapsed"])
        self.assertIsNone(r["execution"])
        self.assertIsNone(time_before_queue(r))
        self.assertAlmostEqual(r["registration_lower"], 0.06)
        self.assertEqual(percentiles([r["registration"], 0.1])["n"], 2)

    def test_nearest_rank(self):
        stats = percentiles([i / 1000 for i in range(1, 61)])
        self.assertEqual(stats, {"n": 60, "p50": 30, "p95": 57, "p99": 60, "max": 60})


if __name__ == "__main__":
    unittest.main()
