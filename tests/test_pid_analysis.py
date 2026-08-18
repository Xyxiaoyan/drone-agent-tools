from __future__ import annotations

import math
import unittest

from drone_agent.log_analysis import LogAnalysisError
from drone_agent.pid_analysis import analyze_pid_records, compare_pid_results


def ardupilot_records(error_scale: float = 1.0, frequency_hz: float = 12.0) -> list[dict]:
    records: list[dict] = []
    sample_rate = 100.0
    actual = 0.0
    for index in range(800):
        time_s = index / sample_rate
        target = 0.0 if time_s < 1.0 else 100.0
        if time_s >= 1.0:
            actual += (target - actual) * 0.08
        actual_with_error = actual - error_scale * 3.0 * math.sin(
            2.0 * math.pi * frequency_hz * time_s
        )
        records.append(
            {
                "type": "PIDR",
                "TimeUS": int(time_s * 1_000_000),
                "Tar": target,
                "Act": actual_with_error,
                "Err": target - actual_with_error,
                "P": (target - actual_with_error) * 0.1,
                "I": 0.2,
                "D": 0.1,
                "FF": target * 0.05,
                "Flags": 0,
            }
        )
        if index % 5 == 0:
            records.append(
                {
                    "type": "MOTB",
                    "TimeUS": int(time_s * 1_000_000),
                    "ThrOut": 0.2 + 0.6 * index / 799,
                }
            )
    return records


def px4_records(error_scale: float = 1.0) -> list[dict]:
    records: list[dict] = []
    for index in range(400):
        time_s = index / 100.0
        target_deg_s = 80.0 * math.sin(2.0 * math.pi * 0.7 * time_s)
        actual_deg_s = target_deg_s - error_scale * 4.0 * math.sin(
            2.0 * math.pi * 9.0 * time_s
        )
        timestamp = int(time_s * 1_000_000)
        records.extend(
            [
                {
                    "type": "VEHICLE_RATES_SETPOINT",
                    "timestamp": timestamp,
                    "roll": math.radians(target_deg_s),
                    "pitch": 0.0,
                    "yaw": 0.0,
                    "thrust_body": [0.0, 0.0, -0.45],
                },
                {
                    "type": "VEHICLE_ANGULAR_VELOCITY",
                    "timestamp_sample": timestamp,
                    "xyz": [math.radians(actual_deg_s), 0.0, 0.0],
                },
                {
                    "type": "RATE_CTRL_STATUS",
                    "timestamp": timestamp,
                    "rollspeed_integ": 0.01 * math.sin(time_s),
                },
            ]
        )
    return records


class PidAnalysisTest(unittest.TestCase):
    def test_ardupilot_native_pid_metrics(self) -> None:
        result = analyze_pid_records(ardupilot_records(), "synthetic.bin")
        roll = result["axes"]["roll"]

        self.assertEqual(result["firmware"], "ArduPilot")
        self.assertTrue(roll["quality"]["usable"])
        self.assertTrue(roll["controller_terms"]["available"])
        self.assertTrue(roll["step_response"]["available"])
        self.assertGreater(roll["tracking"]["error_rms_deg_s"], 0)
        self.assertTrue(roll["throttle_frequency_heatmap"]["available"])
        self.assertIn("never derives or writes", result["parameter_change_policy"])

    def test_spectrum_detects_known_error_frequency(self) -> None:
        result = analyze_pid_records(ardupilot_records(), "spectrum.bin")
        peaks = result["axes"]["roll"]["error_spectrum"]["dominant_peaks"]

        self.assertTrue(any(abs(peak["frequency_hz"] - 12.0) < 0.5 for peak in peaks))

    def test_px4_topics_are_aligned_and_converted(self) -> None:
        result = analyze_pid_records(px4_records(), "synthetic.ulg")
        roll = result["axes"]["roll"]

        self.assertEqual(result["firmware"], "PX4")
        self.assertEqual(roll["quality"]["samples"], 400)
        self.assertTrue(roll["controller_terms"]["available"])
        self.assertIn("complete P/D", roll["controller_terms"]["note"])
        self.assertTrue(roll["throttle_frequency_heatmap"]["available"])

    def test_legacy_px4_vehicle_attitude_rates_are_supported(self) -> None:
        records = px4_records()
        for record in records:
            if record["type"] == "VEHICLE_RATES_SETPOINT":
                record["thrust"] = -record.pop("thrust_body")[2]
            elif record["type"] == "VEHICLE_ANGULAR_VELOCITY":
                rates = record.pop("xyz")
                record["type"] = "VEHICLE_ATTITUDE"
                record["timestamp"] = record.pop("timestamp_sample")
                record["rollspeed"], record["pitchspeed"], record["yawspeed"] = rates

        result = analyze_pid_records(records, "legacy.ulg")

        self.assertEqual(result["firmware"], "PX4")
        self.assertEqual(result["axes"]["roll"]["quality"]["samples"], 400)

    def test_comparison_reports_lower_tracking_error(self) -> None:
        baseline = analyze_pid_records(ardupilot_records(error_scale=2.0), "baseline.bin")
        candidate = analyze_pid_records(ardupilot_records(error_scale=0.5), "candidate.bin")
        comparison = compare_pid_results(baseline, candidate)

        self.assertEqual(comparison["overall_verdict"], "improved")
        self.assertEqual(comparison["axes"]["roll"]["verdict"], "improved")
        self.assertLess(
            comparison["axes"]["roll"]["tracking_error_rms_deg_s"]["delta_pct"],
            -5.0,
        )

    def test_missing_controller_topics_fail_clearly(self) -> None:
        with self.assertRaisesRegex(LogAnalysisError, "no usable rate-controller data"):
            analyze_pid_records([{"type": "GPS", "TimeUS": 1, "Status": 3}])


if __name__ == "__main__":
    unittest.main()
