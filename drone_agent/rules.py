"""Deterministic safety rules for parameter diagnostics."""

from __future__ import annotations

import math
from typing import Any


def _is_zero(value: float) -> bool:
    return math.isclose(value, 0.0, abs_tol=1e-6)


def diagnose_parameters(parameters: dict[str, float], autopilot: str) -> dict[str, Any]:
    """Return conservative findings without inventing tuning values.

    The initial rule set only flags disabled safety features whose semantics are
    stable for the identified firmware family.  PID and filter values require
    log evidence and are deliberately excluded.
    """

    findings: list[dict[str, Any]] = []

    def add(
        rule_id: str,
        parameter: str,
        severity: str,
        message: str,
        recommendation: dict[str, Any] | None = None,
    ) -> None:
        item: dict[str, Any] = {
            "rule_id": rule_id,
            "parameter": parameter,
            "current_value": parameters[parameter],
            "severity": severity,
            "message": message,
        }
        if recommendation is not None:
            item["recommendation"] = recommendation
        findings.append(item)

    if autopilot == "ArduPilot":
        if "ARMING_CHECK" in parameters and _is_zero(parameters["ARMING_CHECK"]):
            add(
                "ardupilot.arming_checks_disabled",
                "ARMING_CHECK",
                "blocker",
                "All ArduPilot arming checks are disabled",
                {
                    "value": 1.0,
                    "reason": "Enable the complete standard arming-check set",
                    "risk": "medium",
                },
            )
        if "FENCE_ENABLE" in parameters and _is_zero(parameters["FENCE_ENABLE"]):
            add(
                "ardupilot.fence_disabled",
                "FENCE_ENABLE",
                "warning",
                "Geofence protection is disabled",
            )
        if "BATT_FS_LOW_ACT" in parameters and _is_zero(parameters["BATT_FS_LOW_ACT"]):
            add(
                "ardupilot.low_battery_action_disabled",
                "BATT_FS_LOW_ACT",
                "warning",
                "Low-battery failsafe action is disabled",
            )
        if "FS_THR_ENABLE" in parameters and _is_zero(parameters["FS_THR_ENABLE"]):
            add(
                "ardupilot.rc_failsafe_disabled",
                "FS_THR_ENABLE",
                "warning",
                "RC throttle failsafe is disabled",
            )

    return {
        "autopilot": autopilot,
        "evaluated_parameter_count": len(parameters),
        "findings": findings,
        "summary": {
            "blockers": sum(item["severity"] == "blocker" for item in findings),
            "warnings": sum(item["severity"] == "warning" for item in findings),
        },
        "scope": (
            "Conservative safety rules only. PID/filter tuning is never inferred from "
            "parameter values alone."
        ),
    }
