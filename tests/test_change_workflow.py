from __future__ import annotations

import tempfile
import unittest

from drone_agent.change_sets import ChangeSetStore
from drone_agent.service import DiagnosticService, ServiceError
from tests.fakes import FakeBackend


class ChangeWorkflowTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.backend = FakeBackend()
        self.service = DiagnosticService(
            self.backend, ChangeSetStore(self.temp_dir.name)
        )

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def prepare(self, changes=None):
        return self.service.prepare_parameter_changes(
            changes
            or [
                {
                    "name": "WPNAV_SPEED",
                    "value": 400,
                    "reason": "Reduce navigation speed for indoor testing",
                }
            ]
        )

    def test_prepare_does_not_write(self) -> None:
        change_set = self.prepare()
        self.assertEqual("prepared", change_set["status"])
        self.assertEqual(500.0, self.backend.parameters["WPNAV_SPEED"])
        self.assertEqual(f"APPLY {change_set['change_set_id']}", change_set["confirmation"])

    def test_apply_verify_and_rollback(self) -> None:
        change_set = self.prepare()
        applied = self.service.apply_parameter_changes(
            change_set["change_set_id"], change_set["confirmation"]
        )
        self.assertTrue(applied["ok"])
        self.assertEqual(400.0, self.backend.parameters["WPNAV_SPEED"])
        self.assertTrue(
            self.service.verify_parameter_changes(change_set["change_set_id"])["verified"]
        )

        rolled_back = self.service.rollback_parameter_changes(
            change_set["change_set_id"], applied["rollback_confirmation"]
        )
        self.assertTrue(rolled_back["ok"])
        self.assertEqual(500.0, self.backend.parameters["WPNAV_SPEED"])

    def test_exact_confirmation_is_required(self) -> None:
        change_set = self.prepare()
        with self.assertRaisesRegex(ServiceError, "exactly match"):
            self.service.apply_parameter_changes(change_set["change_set_id"], "yes")
        self.assertEqual(500.0, self.backend.parameters["WPNAV_SPEED"])

    def test_stale_parameter_blocks_apply(self) -> None:
        change_set = self.prepare()
        self.backend.parameters["WPNAV_SPEED"] = 450.0
        with self.assertRaisesRegex(ServiceError, "changed since preparation"):
            self.service.apply_parameter_changes(
                change_set["change_set_id"], change_set["confirmation"]
            )

    def test_armed_vehicle_blocks_prepare_and_apply(self) -> None:
        self.backend.armed = True
        with self.assertRaisesRegex(ServiceError, "armed"):
            self.prepare()
        self.backend.armed = False
        change_set = self.prepare()
        self.backend.armed = True
        with self.assertRaisesRegex(ServiceError, "armed"):
            self.service.apply_parameter_changes(
                change_set["change_set_id"], change_set["confirmation"]
            )

    def test_partial_failure_rolls_back_prior_writes(self) -> None:
        change_set = self.prepare(
            [
                {"name": "WPNAV_SPEED", "value": 400, "reason": "Controlled speed reduction"},
                {"name": "FENCE_ENABLE", "value": 0, "reason": "Injected test change only"},
            ]
        )
        self.backend.fail_on = "FENCE_ENABLE"
        result = self.service.apply_parameter_changes(
            change_set["change_set_id"], change_set["confirmation"]
        )
        self.assertFalse(result["ok"])
        # The failed parameter could not be positively restored, so the batch
        # reports rollback_failed even though the fake retains its old value.
        self.assertEqual("rollback_failed", result["status"])
        self.assertEqual(500.0, self.backend.parameters["WPNAV_SPEED"])
        self.assertEqual(1.0, self.backend.parameters["FENCE_ENABLE"])


if __name__ == "__main__":
    unittest.main()
