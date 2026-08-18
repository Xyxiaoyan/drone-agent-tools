"""Offline, structured flight-log analysis.

The analyzer intentionally produces evidence and possible causes, not automatic
PID/filter writes.  DataFlash and TLog parsing use pymavlink; ULog parsing is an
optional dependency provided by ``pyulog``.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any


class LogAnalysisError(ValueError):
    """A log cannot be parsed or is unsupported."""


def _number(record: dict[str, Any], *names: str) -> float | None:
    for name in names:
        value = record.get(name)
        if isinstance(value, (int, float)) and math.isfinite(float(value)):
            return float(value)
    return None


def _finding(
    category: str,
    severity: str,
    metric: str,
    value: Any,
    message: str,
    possible_causes: list[str] | None = None,
) -> dict[str, Any]:
    result: dict[str, Any] = {
        "category": category,
        "severity": severity,
        "metric": metric,
        "value": value,
        "message": message,
    }
    if possible_causes:
        result["possible_causes"] = possible_causes
    return result


def analyze_records(records: Iterable[dict[str, Any]], source: str = "in-memory") -> dict[str, Any]:
    counts: Counter[str] = Counter()
    acceleration_magnitudes: list[float] = []
    clipping_events = 0
    gps_fixes: list[float] = []
    gps_satellites: list[float] = []
    gps_hdop: list[float] = []
    battery_voltage: list[float] = []
    battery_remaining: list[float] = []
    error_count = 0

    for record in records:
        message_type = str(record.get("mavpackettype", record.get("type", "UNKNOWN"))).upper()
        counts[message_type] += 1

        if message_type.startswith("IMU") or message_type == "SENSOR_COMBINED":
            x = _number(record, "AccX", "xacc", "accelerometer_m_s2[0]")
            y = _number(record, "AccY", "yacc", "accelerometer_m_s2[1]")
            z = _number(record, "AccZ", "zacc", "accelerometer_m_s2[2]")
            if x is not None and y is not None and z is not None:
                acceleration_magnitudes.append(math.sqrt(x * x + y * y + z * z))
            for key in ("Clip", "Clip0", "Clip1", "Clip2", "clipping"):
                value = _number(record, key)
                if value is not None and value > 0:
                    clipping_events += int(value)

        if message_type.startswith("GPS") or message_type == "VEHICLE_GPS_POSITION":
            fix = _number(record, "Status", "fix_type", "fix_type_code")
            satellites = _number(record, "NSats", "satellites_visible", "satellites_used")
            hdop = _number(record, "HDop", "eph", "hdop")
            if hdop is not None and hdop > 50:
                hdop /= 100.0
            if fix is not None:
                gps_fixes.append(fix)
            if satellites is not None:
                gps_satellites.append(satellites)
            if hdop is not None:
                gps_hdop.append(hdop)

        if message_type in {"BAT", "BATT", "BATTERY_STATUS", "SYS_STATUS"}:
            voltage = _number(record, "Volt", "voltage_v", "voltage_battery")
            if voltage is not None and voltage > 100:
                voltage /= 1000.0
            remaining = _number(record, "RemPct", "battery_remaining", "remaining_pct")
            if voltage is not None and voltage > 0:
                battery_voltage.append(voltage)
            if remaining is not None and remaining >= 0:
                battery_remaining.append(remaining)

        if message_type in {"ERR", "ERROR", "EVENT"}:
            error_count += 1

    findings: list[dict[str, Any]] = []
    if clipping_events:
        findings.append(
            _finding(
                "vibration",
                "warning",
                "imu_clipping_events",
                clipping_events,
                "IMU clipping was recorded",
                ["propeller or motor imbalance", "rigid or loose flight-controller mounting"],
            )
        )
    if acceleration_magnitudes:
        mean_square = sum(value * value for value in acceleration_magnitudes) / len(
            acceleration_magnitudes
        )
        rms = math.sqrt(mean_square)
        peak = max(acceleration_magnitudes)
        if peak > 30.0:
            findings.append(
                _finding(
                    "vibration",
                    "warning",
                    "acceleration_peak_m_s2",
                    round(peak, 3),
                    "Acceleration peak exceeds the conservative first-pass threshold",
                    ["airframe vibration", "impact or aggressive maneuver"],
                )
            )
    else:
        rms = None
        peak = None

    bad_fix_count = sum(value < 3 for value in gps_fixes)
    if bad_fix_count:
        findings.append(
            _finding(
                "gps",
                "warning",
                "samples_without_3d_fix",
                bad_fix_count,
                "Some GPS samples did not have a 3D fix",
                ["obstructed sky view", "RF interference", "startup acquisition period"],
            )
        )
    if gps_hdop and max(gps_hdop) > 2.0:
        findings.append(
            _finding(
                "gps",
                "warning",
                "maximum_hdop",
                round(max(gps_hdop), 3),
                "GPS HDOP exceeded 2.0",
                ["poor satellite geometry", "partial sky obstruction"],
            )
        )
    if battery_remaining and min(battery_remaining) < 20:
        findings.append(
            _finding(
                "battery",
                "warning",
                "minimum_remaining_pct",
                round(min(battery_remaining), 2),
                "Battery remaining fell below 20%",
            )
        )
    if error_count:
        findings.append(
            _finding(
                "events",
                "warning",
                "error_event_count",
                error_count,
                "The log contains error/event records requiring detailed review",
            )
        )

    highest = "info"
    if any(item["severity"] == "warning" for item in findings):
        highest = "warning"
    if any(item["severity"] == "critical" for item in findings):
        highest = "critical"

    return {
        "source": source,
        "severity": highest,
        "message_counts": dict(sorted(counts.items())),
        "metrics": {
            "vibration": {
                "samples": len(acceleration_magnitudes),
                "acceleration_rms_m_s2": round(rms, 3) if rms is not None else None,
                "acceleration_peak_m_s2": round(peak, 3) if peak is not None else None,
                "clipping_events": clipping_events,
            },
            "gps": {
                "samples": len(gps_fixes),
                "minimum_satellites": min(gps_satellites) if gps_satellites else None,
                "maximum_hdop": round(max(gps_hdop), 3) if gps_hdop else None,
                "samples_without_3d_fix": bad_fix_count,
            },
            "battery": {
                "samples": max(len(battery_voltage), len(battery_remaining)),
                "minimum_voltage_v": round(min(battery_voltage), 3) if battery_voltage else None,
                "minimum_remaining_pct": (
                    round(min(battery_remaining), 2) if battery_remaining else None
                ),
            },
        },
        "findings": findings,
        "parameter_change_policy": (
            "No parameter change is generated automatically. Findings must be reviewed and "
            "mechanical causes excluded before preparing a change set."
        ),
    }


def _iter_mavlink(path: Path) -> Iterator[dict[str, Any]]:
    try:
        from pymavlink import mavutil
    except ImportError as exc:  # pragma: no cover - deployment dependency
        raise LogAnalysisError("pymavlink is required for DataFlash/TLog analysis") from exc
    try:
        connection = mavutil.mavlink_connection(str(path))
        while True:
            message = connection.recv_match(blocking=False)
            if message is None:
                break
            if message.get_type() == "BAD_DATA":
                continue
            yield message.to_dict()
    except Exception as exc:
        raise LogAnalysisError(f"failed to parse {path.name}: {exc}") from exc


def _iter_ulog(path: Path) -> Iterator[dict[str, Any]]:
    try:
        from pyulog import ULog
    except ImportError as exc:  # pragma: no cover - optional dependency
        raise LogAnalysisError(
            "pyulog is required for .ulg analysis; run: pip install pyulog"
        ) from exc
    try:
        ulog = ULog(str(path))
        for dataset in ulog.data_list:
            keys = list(dataset.data.keys())
            if not keys:
                continue
            length = len(dataset.data[keys[0]])
            for index in range(length):
                record: dict[str, Any] = {
                    "type": dataset.name.upper(),
                    "_multi_id": int(getattr(dataset, "multi_id", 0)),
                }
                for key in keys:
                    value = dataset.data[key][index]
                    try:
                        record[key] = value.item()
                    except (AttributeError, ValueError):
                        record[key] = value.tolist() if hasattr(value, "tolist") else value
                yield record
    except Exception as exc:
        raise LogAnalysisError(f"failed to parse {path.name}: {exc}") from exc


def analyze_log(path_value: str | Path) -> dict[str, Any]:
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise LogAnalysisError(f"log file does not exist: {path}")
    if path.stat().st_size == 0:
        raise LogAnalysisError("log file is empty")
    suffix = path.suffix.lower()
    if suffix in {".bin", ".tlog", ".log"}:
        records = _iter_mavlink(path)
    elif suffix == ".ulg":
        records = _iter_ulog(path)
    else:
        raise LogAnalysisError("supported log formats are .bin, .tlog, .log, and .ulg")
    result = analyze_records(records, str(path))
    result["format"] = suffix.lstrip(".")
    result["size_bytes"] = path.stat().st_size
    return result
