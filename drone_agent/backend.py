"""Vehicle backends used by the diagnostic service.

The public service depends on the small :class:`VehicleBackend` protocol so the
safety workflow can be tested without a flight controller.  Pymavlink is only
imported when a real connection is opened.
"""

from __future__ import annotations

import math
import threading
import time
from typing import Any, Protocol

DEFAULT_CONNECTION = "udp:127.0.0.1:14550"


class BackendError(RuntimeError):
    """A stable, user-facing backend failure."""


class VehicleBackend(Protocol):
    connection_string: str

    def get_context(self) -> dict[str, Any]: ...

    def run_preflight(self) -> dict[str, Any]: ...

    def read_parameter(self, name: str) -> float | None: ...

    def list_parameters(self) -> dict[str, float]: ...

    def write_parameter(self, name: str, value: float) -> dict[str, Any]: ...

    def close(self) -> None: ...


def _parameter_name(value: Any) -> str:
    if isinstance(value, bytes):
        return value.decode("ascii", errors="ignore").rstrip("\x00")
    return str(value).rstrip("\x00")


class PymavlinkBackend:
    """A persistent, serialized pymavlink connection.

    Calls are serialized because pymavlink's receive queue is shared.  MCP and
    in-process adapters reuse one backend per connection string through
    :class:`ServiceRegistry`.
    """

    def __init__(
        self,
        connection_string: str = DEFAULT_CONNECTION,
        heartbeat_timeout: float = 10.0,
    ):
        try:
            from pymavlink import mavutil
        except ImportError as exc:  # pragma: no cover - depends on deployment
            raise BackendError("pymavlink is not installed; run: pip install pymavlink") from exc

        self._mavutil = mavutil
        self.connection_string = connection_string
        self._lock = threading.RLock()
        try:
            self._connection = mavutil.mavlink_connection(connection_string)
            heartbeat = self._connection.wait_heartbeat(timeout=heartbeat_timeout)
        except Exception as exc:
            raise BackendError(f"cannot connect to {connection_string}: {exc}") from exc
        if heartbeat is None:
            raise BackendError(
                f"no heartbeat received from {connection_string} within {heartbeat_timeout:g}s"
            )
        self._heartbeat = heartbeat

    def close(self) -> None:
        with self._lock:
            close = getattr(self._connection, "close", None)
            if close:
                close()

    def _receive(self, message_type: str, timeout: float) -> Any | None:
        return self._connection.recv_match(type=message_type, blocking=True, timeout=timeout)

    def _latest_or_receive(self, message_type: str, timeout: float = 2.0) -> Any | None:
        message = self._connection.messages.get(message_type)
        return message if message is not None else self._receive(message_type, timeout)

    def _heartbeat_context(self) -> dict[str, Any]:
        hb = self._heartbeat
        flags = self._mavutil.mavlink.MAV_MODE_FLAG
        autopilots = {3: "PX4", 12: "ArduPilot"}
        return {
            "system_id": hb.get_srcSystem(),
            "component_id": hb.get_srcComponent(),
            "autopilot": autopilots.get(hb.autopilot, f"unknown({hb.autopilot})"),
            "autopilot_code": hb.autopilot,
            "vehicle_type": hb.type,
            "armed": bool(hb.base_mode & flags.SAFETY_ARMED),
            "flight_mode": getattr(self._connection, "flightmode", "UNKNOWN"),
            "connection": self.connection_string,
        }

    def get_context(self) -> dict[str, Any]:
        with self._lock:
            heartbeat = self._receive("HEARTBEAT", 1.0)
            if heartbeat is not None:
                self._heartbeat = heartbeat
            context = self._heartbeat_context()
            status = self._latest_or_receive("SYS_STATUS")
            gps = self._latest_or_receive("GPS_RAW_INT")
            if status is not None:
                context["battery"] = {
                    "remaining_pct": (
                        status.battery_remaining if status.battery_remaining >= 0 else None
                    ),
                    "voltage_v": (
                        status.voltage_battery / 1000.0
                        if status.voltage_battery != 0xFFFF
                        else None
                    ),
                    "current_a": (
                        status.current_battery / 100.0 if status.current_battery != -1 else None
                    ),
                }
            if gps is not None:
                context["gps"] = {
                    "fix_type": gps.fix_type,
                    "satellites": gps.satellites_visible,
                    "hdop": gps.eph / 100.0 if gps.eph != 0xFFFF else None,
                    "lat": gps.lat / 1e7,
                    "lon": gps.lon / 1e7,
                    "alt_m": gps.alt / 1000.0,
                }
            return context

    def run_preflight(self) -> dict[str, Any]:
        with self._lock:
            context = self.get_context()
            checks: list[dict[str, Any]] = []

            def add(check_id: str, status: str, severity: str, message: str) -> None:
                checks.append(
                    {"id": check_id, "status": status, "severity": severity, "message": message}
                )

            if context["armed"]:
                add("vehicle.armed", "fail", "blocker", "Vehicle is already armed")
            else:
                add("vehicle.armed", "pass", "info", "Vehicle is disarmed")

            gps = context.get("gps")
            if gps is None:
                add("gps.available", "fail", "blocker", "GPS status is unavailable")
            elif gps["fix_type"] < 3:
                add(
                    "gps.fix",
                    "fail",
                    "blocker",
                    f"GPS fix type is {gps['fix_type']}; 3D fix required",
                )
            else:
                add("gps.fix", "pass", "info", "GPS has a 3D fix")
                satellites = gps.get("satellites")
                if satellites is not None and satellites < 6:
                    add(
                        "gps.satellites",
                        "warn",
                        "warning",
                        f"Only {satellites} satellites visible",
                    )
                hdop = gps.get("hdop")
                if hdop is not None and hdop > 2.0:
                    add("gps.hdop", "warn", "warning", f"GPS HDOP is {hdop:.2f}")

            battery = context.get("battery")
            if battery is None:
                add("battery.available", "warn", "warning", "Battery status is unavailable")
            else:
                remaining = battery.get("remaining_pct")
                if remaining is not None and remaining < 20:
                    add("battery.remaining", "fail", "blocker", f"Battery is at {remaining}%")
                elif remaining is not None:
                    add("battery.remaining", "pass", "info", f"Battery is at {remaining}%")

            system_status = self._latest_or_receive("SYS_STATUS")
            if system_status is not None:
                present_enabled = (
                    system_status.onboard_control_sensors_present
                    & system_status.onboard_control_sensors_enabled
                )
                unhealthy = present_enabled & ~system_status.onboard_control_sensors_health
                if unhealthy:
                    add(
                        "sensors.health",
                        "fail",
                        "blocker",
                        f"Enabled sensor health mask has failures: 0x{unhealthy:x}",
                    )
                else:
                    add("sensors.health", "pass", "info", "Enabled sensors report healthy")

            return {
                "ready": not any(check["severity"] == "blocker" for check in checks),
                "checks": checks,
                "context": context,
            }

    def read_parameter(self, name: str) -> float | None:
        with self._lock:
            self._connection.mav.param_request_read_send(
                self._connection.target_system,
                self._connection.target_component,
                name.encode("ascii"),
                -1,
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                message = self._receive("PARAM_VALUE", min(0.5, deadline - time.monotonic()))
                if message is not None and _parameter_name(message.param_id) == name:
                    return float(message.param_value)
            return None

    def list_parameters(self) -> dict[str, float]:
        with self._lock:
            self._connection.mav.param_request_list_send(
                self._connection.target_system, self._connection.target_component
            )
            parameters: dict[str, float] = {}
            expected_count: int | None = None
            deadline = time.monotonic() + 25.0
            quiet_deadline: float | None = None
            while time.monotonic() < deadline:
                message = self._receive("PARAM_VALUE", 0.5)
                if message is None:
                    if parameters and quiet_deadline is None:
                        quiet_deadline = time.monotonic() + 1.0
                    if quiet_deadline is not None and time.monotonic() >= quiet_deadline:
                        break
                    continue
                quiet_deadline = None
                parameters[_parameter_name(message.param_id)] = float(message.param_value)
                if message.param_count not in (-1, 0xFFFF):
                    expected_count = int(message.param_count)
                if expected_count is not None and len(parameters) >= expected_count:
                    break
            if not parameters:
                raise BackendError("flight controller returned no parameters")
            return dict(sorted(parameters.items()))

    def write_parameter(self, name: str, value: float) -> dict[str, Any]:
        if not math.isfinite(value):
            raise BackendError("parameter value must be finite")
        with self._lock:
            self._connection.mav.param_set_send(
                self._connection.target_system,
                self._connection.target_component,
                name.encode("ascii"),
                float(value),
                self._mavutil.mavlink.MAV_PARAM_TYPE_REAL32,
            )
            deadline = time.monotonic() + 5.0
            while time.monotonic() < deadline:
                message = self._receive("PARAM_VALUE", min(0.5, deadline - time.monotonic()))
                if message is not None and _parameter_name(message.param_id) == name:
                    actual = float(message.param_value)
                    return {
                        "name": name,
                        "requested": float(value),
                        "actual": actual,
                        "verified": math.isclose(actual, float(value), rel_tol=1e-5, abs_tol=1e-5),
                    }
            return {
                "name": name,
                "requested": float(value),
                "actual": None,
                "verified": False,
                "error": "flight controller did not confirm the parameter write",
            }
