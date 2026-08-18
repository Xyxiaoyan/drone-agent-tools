from __future__ import annotations

import tempfile
import unittest

from drone_agent.change_sets import ChangeSetStore
from drone_agent.log_analysis import analyze_records
from drone_agent.rules import diagnose_parameters
from drone_agent.service import DiagnosticService, ServiceRegistry, dispatch_request
from tests.fakes import FakeBackend


class DiagnosticsTest(unittest.TestCase):
    def test_parameter_rules_are_conservative(self) -> None:
        result = diagnose_parameters(
            {"ARMING_CHECK": 0.0, "FENCE_ENABLE": 0.0, "ATC_RAT_RLL_P": 0.15},
            "ArduPilot",
        )
        rule_ids = {finding["rule_id"] for finding in result["findings"]}
        self.assertIn("ardupilot.arming_checks_disabled", rule_ids)
        self.assertIn("ardupilot.fence_disabled", rule_ids)
        self.assertFalse(any("ATC_RAT" in finding["parameter"] for finding in result["findings"]))

    def test_preflight_includes_parameter_blockers(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            service = DiagnosticService(FakeBackend(), ChangeSetStore(temp_dir))
            result = service.run_preflight()
        self.assertFalse(result["ready"])
        self.assertTrue(
            any(check["id"] == "ardupilot.arming_checks_disabled" for check in result["checks"])
        )

    def test_log_analysis_returns_evidence_without_parameter_writes(self) -> None:
        result = analyze_records(
            [
                {"type": "IMU", "AccX": 0.0, "AccY": 0.0, "AccZ": 9.8, "Clip": 2},
                {"type": "IMU", "AccX": 35.0, "AccY": 0.0, "AccZ": 9.8},
                {"type": "GPS", "Status": 2, "NSats": 5, "HDop": 250},
                {"type": "BAT", "Volt": 14.8, "RemPct": 15},
            ]
        )
        self.assertEqual("warning", result["severity"])
        self.assertGreaterEqual(len(result["findings"]), 4)
        self.assertIn("No parameter change", result["parameter_change_policy"])

    def test_flight_control_actions_are_not_exposed(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            registry = ServiceRegistry(temp_dir, backend_factory=FakeBackend)
            for action in ("arm", "takeoff", "land", "goto", "raw_command"):
                result = dispatch_request({"action": action}, registry)
                self.assertFalse(result["ok"])
                self.assertEqual("UNKNOWN_ACTION", result["code"])

    def test_dispatch_propagates_apply_failure(self) -> None:
        backend = FakeBackend()
        with tempfile.TemporaryDirectory() as temp_dir:
            registry = ServiceRegistry(temp_dir, backend_factory=lambda unused: backend)
            prepared = dispatch_request(
                {
                    "action": "prepare_param_changes",
                    "connect": backend.connection_string,
                    "changes": [
                        {
                            "name": "WPNAV_SPEED",
                            "value": 400,
                            "reason": "Controlled speed reduction",
                        }
                    ],
                },
                registry,
            )["data"]
            backend.fail_on = "WPNAV_SPEED"
            result = dispatch_request(
                {
                    "action": "apply_param_changes",
                    "connect": backend.connection_string,
                    "change_set_id": prepared["change_set_id"],
                    "confirmation": prepared["confirmation"],
                },
                registry,
            )
        self.assertFalse(result["ok"])
        self.assertEqual("OPERATION_FAILED", result["code"])


if __name__ == "__main__":
    unittest.main()
