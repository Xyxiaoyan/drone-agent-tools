from __future__ import annotations

from typing import Any


class FakeBackend:
    def __init__(self, connection_string: str = "fake:vehicle"):
        self.connection_string = connection_string
        self.parameters = {
            "ARMING_CHECK": 0.0,
            "BATT_FS_LOW_ACT": 0.0,
            "FENCE_ENABLE": 1.0,
            "WPNAV_SPEED": 500.0,
        }
        self.armed = False
        self.fail_on: str | None = None
        self.write_history: list[tuple[str, float]] = []

    def get_context(self) -> dict[str, Any]:
        return {
            "system_id": 1,
            "component_id": 1,
            "autopilot": "ArduPilot",
            "vehicle_type": 2,
            "armed": self.armed,
            "flight_mode": "STABILIZE",
        }

    def run_preflight(self) -> dict[str, Any]:
        return {
            "ready": True,
            "checks": [
                {"id": "gps.fix", "status": "pass", "severity": "info", "message": "ok"}
            ],
            "context": self.get_context(),
        }

    def read_parameter(self, name: str) -> float | None:
        return self.parameters.get(name)

    def list_parameters(self) -> dict[str, float]:
        return dict(self.parameters)

    def write_parameter(self, name: str, value: float) -> dict[str, Any]:
        self.write_history.append((name, value))
        if name == self.fail_on:
            return {
                "name": name,
                "requested": value,
                "actual": self.parameters.get(name),
                "verified": False,
                "error": "injected write failure",
            }
        self.parameters[name] = float(value)
        return {
            "name": name,
            "requested": value,
            "actual": float(value),
            "verified": True,
        }

    def close(self) -> None:
        pass
