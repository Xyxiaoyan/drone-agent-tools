"""Native, read-only PID analysis for ArduPilot DataFlash and PX4 ULog files."""

from __future__ import annotations

import bisect
import cmath
import math
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from statistics import median
from typing import Any

from .log_analysis import LogAnalysisError, _iter_mavlink, _iter_ulog

AXES = ("roll", "pitch", "yaw")
ARDUPILOT_PID_MESSAGES = {"PIDR": "roll", "PIDP": "pitch", "PIDY": "yaw"}
MAX_AXIS_SAMPLES = 250_000


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    result = float(value)
    return result if math.isfinite(result) else None


def _number(record: dict[str, Any], *names: str) -> float | None:
    for name in names:
        value = _finite(record.get(name))
        if value is not None:
            return value
    return None


def _vector_component(record: dict[str, Any], name: str, index: int) -> float | None:
    direct = _number(record, f"{name}[{index}]", f"{name}_{index}")
    if direct is not None:
        return direct
    value = record.get(name)
    if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and index < len(value):
        return _finite(value[index])
    return None


def _timestamp_seconds(record: dict[str, Any]) -> float | None:
    for key in ("TimeUS", "SampleUS", "timestamp_sample", "timestamp", "time_usec"):
        value = _number(record, key)
        if value is not None:
            return value / 1_000_000.0
    value = _number(record, "TimeMS", "time_boot_ms")
    if value is not None:
        return value / 1_000.0
    return _number(record, "_timestamp")


def _message_type(record: dict[str, Any]) -> str:
    return str(record.get("mavpackettype", record.get("type", "UNKNOWN"))).upper()


def _normalize_throttle(value: float | None) -> float | None:
    if value is None or value < 0:
        return None
    if value <= 1.2:
        return min(value, 1.0)
    if value <= 1_000.0:
        return min(value / 1_000.0, 1.0)
    return None


def _percentile(values: Sequence[float], percentile: float) -> float:
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] * (1.0 - fraction) + ordered[upper] * fraction


def _rms(values: Sequence[float]) -> float:
    return math.sqrt(sum(value * value for value in values) / len(values))


def _round(value: float | None, digits: int = 4) -> float | None:
    return round(value, digits) if value is not None and math.isfinite(value) else None


def _median_step(points: Sequence[tuple[float, Any]]) -> float | None:
    steps = [
        points[index][0] - points[index - 1][0]
        for index in range(1, len(points))
        if points[index][0] > points[index - 1][0]
    ]
    return median(steps) if steps else None


def _interpolate(
    points: Sequence[tuple[float, float]],
    timestamp: float,
    max_gap: float,
    times: Sequence[float] | None = None,
) -> float | None:
    if not points or timestamp < points[0][0] or timestamp > points[-1][0]:
        return None
    times = times if times is not None else [point[0] for point in points]
    index = bisect.bisect_left(times, timestamp)
    if index < len(points) and points[index][0] == timestamp:
        return points[index][1]
    if index == 0 or index == len(points):
        return None
    left_time, left_value = points[index - 1]
    right_time, right_value = points[index]
    span = right_time - left_time
    if span <= 0 or span > max_gap:
        return None
    fraction = (timestamp - left_time) / span
    return left_value + fraction * (right_value - left_value)


def _nearest(
    points: Sequence[tuple[float, float]],
    timestamp: float,
    max_gap: float,
    times: Sequence[float] | None = None,
) -> float | None:
    if not points:
        return None
    times = times if times is not None else [point[0] for point in points]
    index = bisect.bisect_left(times, timestamp)
    candidates = []
    if index < len(points):
        candidates.append(points[index])
    if index:
        candidates.append(points[index - 1])
    closest = min(candidates, key=lambda point: abs(point[0] - timestamp))
    return closest[1] if abs(closest[0] - timestamp) <= max_gap else None


def _extract_pid_series(
    records: Iterable[dict[str, Any]],
) -> tuple[str, dict[str, list[dict[str, Any]]], Counter[str], list[str]]:
    counts: Counter[str] = Counter()
    ardupilot: dict[str, list[dict[str, Any]]] = {axis: [] for axis in AXES}
    ardupilot_throttle: list[tuple[float, float]] = []
    px4_target: dict[str, list[tuple[float, float, float | None]]] = {
        axis: [] for axis in AXES
    }
    px4_actual: dict[str, list[tuple[float, float]]] = {axis: [] for axis in AXES}
    px4_integrator: dict[str, list[tuple[float, float]]] = {axis: [] for axis in AXES}
    px4_throttle: list[tuple[float, float]] = []
    truncated_axes: set[str] = set()

    for record in records:
        record_type = _message_type(record)
        counts[record_type] += 1
        timestamp = _timestamp_seconds(record)
        if timestamp is None:
            continue
        if record_type in {
            "VEHICLE_RATES_SETPOINT",
            "VEHICLE_ANGULAR_VELOCITY",
            "VEHICLE_ATTITUDE",
            "RATE_CTRL_STATUS",
            "ACTUATOR_MOTORS",
            "ACTUATOR_OUTPUTS",
        } and _number(record, "_multi_id") not in {None, 0.0}:
            continue

        axis = ARDUPILOT_PID_MESSAGES.get(record_type)
        if axis:
            target = _number(record, "Tar", "target")
            actual = _number(record, "Act", "actual")
            if target is None or actual is None:
                continue
            if len(ardupilot[axis]) >= MAX_AXIS_SAMPLES:
                truncated_axes.add(axis)
                continue
            ardupilot[axis].append(
                {
                    "time_s": timestamp,
                    "target": target,
                    "actual": actual,
                    "error": target - actual,
                    "p": _number(record, "P"),
                    "i": _number(record, "I"),
                    "d": _number(record, "D"),
                    "ff": _number(record, "FF"),
                    "dff": _number(record, "DFF"),
                    "dmod": _number(record, "Dmod"),
                    "slew_rate": _number(record, "SRate"),
                    "flags": int(_number(record, "Flags") or 0),
                    "throttle": None,
                }
            )
            continue

        if record_type in {"MOTB", "CTUN"}:
            throttle = _normalize_throttle(_number(record, "ThrOut", "ThO"))
            if throttle is not None:
                ardupilot_throttle.append((timestamp, throttle))
            continue

        if record_type == "VEHICLE_RATES_SETPOINT":
            thrust_z = _vector_component(record, "thrust_body", 2)
            throttle = (
                _normalize_throttle(-thrust_z)
                if thrust_z is not None
                else _normalize_throttle(_number(record, "thrust"))
            )
            for current_axis in AXES:
                value = _number(record, current_axis)
                if value is not None:
                    px4_target[current_axis].append(
                        (timestamp, math.degrees(value), throttle)
                    )
            continue

        if record_type == "VEHICLE_ANGULAR_VELOCITY":
            for index, current_axis in enumerate(AXES):
                value = _vector_component(record, "xyz", index)
                if value is not None:
                    px4_actual[current_axis].append((timestamp, math.degrees(value)))
            continue

        if record_type == "VEHICLE_ATTITUDE":
            for current_axis in AXES:
                value = _number(record, f"{current_axis}speed")
                if value is not None:
                    px4_actual[current_axis].append((timestamp, math.degrees(value)))
            continue

        if record_type == "RATE_CTRL_STATUS":
            for current_axis in AXES:
                value = _number(record, f"{current_axis}speed_integ")
                if value is not None:
                    px4_integrator[current_axis].append((timestamp, value))
            continue

        if record_type == "ACTUATOR_MOTORS":
            controls = [
                value
                for index in range(12)
                if (value := _vector_component(record, "control", index)) is not None
                and value >= 0
            ]
            if controls:
                px4_throttle.append((timestamp, sum(controls) / len(controls)))

        if record_type == "ACTUATOR_OUTPUTS":
            output_count = int(_number(record, "noutputs") or 0)
            outputs = [
                value
                for index in range(min(output_count, 12))
                if (value := _vector_component(record, "output", index)) is not None
                and 800.0 <= value <= 2_200.0
            ]
            if outputs:
                average = sum(outputs) / len(outputs)
                px4_throttle.append((timestamp, max(0.0, min((average - 1_000.0) / 1_000.0, 1.0))))

    limitations: list[str] = []
    if truncated_axes:
        limitations.append(
            "The first 250000 usable samples per axis were analyzed; longer logs were truncated."
        )

    if any(ardupilot.values()):
        ardupilot_throttle.sort()
        throttle_times = [point[0] for point in ardupilot_throttle]
        throttle_step = _median_step(ardupilot_throttle) or 0.02
        max_throttle_gap = max(0.1, throttle_step * 5.0)
        for samples in ardupilot.values():
            samples.sort(key=lambda sample: sample["time_s"])
            for sample in samples:
                sample["throttle"] = _nearest(
                    ardupilot_throttle,
                    sample["time_s"],
                    max_throttle_gap,
                    throttle_times,
                )
        return "ArduPilot", ardupilot, counts, limitations

    series: dict[str, list[dict[str, Any]]] = {axis: [] for axis in AXES}
    px4_throttle.sort()
    for axis in AXES:
        targets = sorted((time, value) for time, value, unused in px4_target[axis])
        target_throttle = sorted(
            (time, throttle)
            for time, unused, throttle in px4_target[axis]
            if throttle is not None
        )
        actuals = sorted(px4_actual[axis])
        integrators = sorted(px4_integrator[axis])
        if not targets or not actuals:
            continue
        target_step = _median_step(targets) or 0.01
        target_gap = max(0.05, target_step * 5.0)
        target_times = [point[0] for point in targets]
        integrator_step = _median_step(integrators) or 0.02
        integrator_gap = max(0.1, integrator_step * 5.0)
        integrator_times = [point[0] for point in integrators]
        throttle_points = target_throttle or px4_throttle
        throttle_step = _median_step(throttle_points) or 0.02
        throttle_gap = max(0.1, throttle_step * 5.0)
        throttle_times = [point[0] for point in throttle_points]
        for timestamp, actual in actuals[:MAX_AXIS_SAMPLES]:
            target = _interpolate(targets, timestamp, target_gap, target_times)
            if target is None:
                continue
            series[axis].append(
                {
                    "time_s": timestamp,
                    "target": target,
                    "actual": actual,
                    "error": target - actual,
                    "i_state": _interpolate(
                        integrators, timestamp, integrator_gap, integrator_times
                    ),
                    "throttle": _interpolate(
                        throttle_points, timestamp, throttle_gap, throttle_times
                    ),
                    "flags": 0,
                }
            )
        if len(actuals) > MAX_AXIS_SAMPLES:
            truncated_axes.add(axis)

    if truncated_axes and not limitations:
        limitations.append(
            "The first 250000 usable samples per axis were analyzed; longer logs were truncated."
        )
    if any(series.values()):
        limitations.append(
            "PX4 rate logs expose the controller integrator state but not complete P/D output "
            "terms; unavailable controller contributions are not inferred."
        )
        return "PX4", series, counts, limitations

    raise LogAnalysisError(
        "no usable rate-controller data found; ArduPilot requires PIDR/PIDP/PIDY and PX4 "
        "requires vehicle_rates_setpoint plus vehicle_angular_velocity (or legacy "
        "vehicle_attitude rates)"
    )


def _quality(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    times = [sample["time_s"] for sample in samples]
    steps = [
        times[index] - times[index - 1]
        for index in range(1, len(times))
        if times[index] > times[index - 1]
    ]
    if not steps:
        return {
            "usable": False,
            "reason": "fewer than two distinct timestamps",
            "samples": len(samples),
        }
    median_step = median(steps)
    gap_limit = median_step * 3.0
    return {
        "usable": len(samples) >= 32,
        "reason": None if len(samples) >= 32 else "at least 32 aligned samples are required",
        "samples": len(samples),
        "duration_s": _round(times[-1] - times[0], 3),
        "sample_rate_hz": _round(1.0 / median_step, 2) if median_step > 0 else None,
        "maximum_gap_s": _round(max(steps), 4),
        "large_gap_count": sum(step > gap_limit for step in steps),
    }


def _correlation(first: Sequence[float], second: Sequence[float]) -> float | None:
    first_mean = sum(first) / len(first)
    second_mean = sum(second) / len(second)
    covariance = sum(
        (left - first_mean) * (right - second_mean)
        for left, right in zip(first, second, strict=True)
    )
    first_variance = sum((value - first_mean) ** 2 for value in first)
    second_variance = sum((value - second_mean) ** 2 for value in second)
    denominator = math.sqrt(first_variance * second_variance)
    return covariance / denominator if denominator > 0 else None


def _tracking_metrics(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    target = [sample["target"] for sample in samples]
    actual = [sample["actual"] for sample in samples]
    errors = [sample["error"] for sample in samples]
    target_rms = _rms(target)
    error_rms = _rms(errors)
    flags = [int(sample.get("flags", 0)) for sample in samples]
    limit_count = sum(bool(flag & 1) for flag in flags)
    pd_limit_count = sum(bool(flag & 2) for flag in flags)
    return {
        "target_rms_deg_s": _round(target_rms),
        "actual_rms_deg_s": _round(_rms(actual)),
        "error_rms_deg_s": _round(error_rms),
        "error_mae_deg_s": _round(sum(abs(value) for value in errors) / len(errors)),
        "error_p95_abs_deg_s": _round(_percentile([abs(value) for value in errors], 0.95)),
        "error_peak_abs_deg_s": _round(max(abs(value) for value in errors)),
        "error_bias_deg_s": _round(sum(errors) / len(errors)),
        "normalized_error_rms": _round(error_rms / target_rms)
        if target_rms > 1e-6
        else None,
        "target_actual_correlation": _round(_correlation(target, actual)),
        "controller_limit_ratio": _round(limit_count / len(samples)),
        "pd_sum_limit_ratio": _round(pd_limit_count / len(samples)),
    }


def _controller_terms(samples: Sequence[dict[str, Any]], firmware: str) -> dict[str, Any]:
    if firmware == "PX4":
        values = [sample["i_state"] for sample in samples if sample.get("i_state") is not None]
        return {
            "available": bool(values),
            "integrator_state_rms": _round(_rms(values)) if values else None,
            "note": (
                "rate_ctrl_status integrator state only; complete P/D output terms are not logged"
            ),
        }
    metrics: dict[str, float] = {}
    for name in ("p", "i", "d", "ff", "dff", "dmod", "slew_rate"):
        values = [sample[name] for sample in samples if sample.get(name) is not None]
        if values:
            metrics[f"{name}_rms"] = _round(_rms(values)) or 0.0
    return {
        "available": bool(metrics),
        "rms": metrics,
        "note": "Logged controller contributions; values are evidence, not gain recommendations.",
    }


def _first_crossing_time(
    indexes: Sequence[int],
    fractions: Sequence[float],
    times: Sequence[float],
    event_time: float,
    level: float,
) -> float | None:
    for current, fraction in zip(indexes, fractions, strict=True):
        if fraction >= level:
            return times[current] - event_time
    return None


def _detect_step_response(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    if len(samples) < 32:
        return {"available": False, "reason": "at least 32 samples are required"}
    times = [sample["time_s"] for sample in samples]
    targets = [sample["target"] for sample in samples]
    actuals = [sample["actual"] for sample in samples]
    deltas = [abs(targets[index] - targets[index - 1]) for index in range(1, len(samples))]
    target_span = _percentile(targets, 0.95) - _percentile(targets, 0.05)
    threshold = max(10.0, median(deltas) * 6.0, target_span * 0.08)
    candidate_indexes = [
        index
        for index in range(1, len(samples))
        if abs(targets[index] - targets[index - 1]) >= threshold
    ]
    events: list[dict[str, Any]] = []
    previous_time = -math.inf
    sample_rate = _quality(samples).get("sample_rate_hz") or 10
    for index in candidate_indexes:
        if times[index] - previous_time < 0.5:
            continue
        previous_time = times[index]
        pre_start = bisect.bisect_left(times, times[index] - 0.25, 0, index)
        post_end = bisect.bisect_right(times, times[index] + 1.5, index)
        pre_indexes = list(range(pre_start, index))
        post_indexes = list(range(index, post_end))
        if len(pre_indexes) < 3 or len(post_indexes) < 8:
            continue
        baseline_target = median([targets[current] for current in pre_indexes])
        plateau_indexes = [
            current
            for current in post_indexes
            if 0.08 <= times[current] - times[index] <= 0.4
        ]
        if len(plateau_indexes) < 3:
            continue
        new_target = median([targets[current] for current in plateau_indexes])
        amplitude = new_target - baseline_target
        if abs(amplitude) < threshold:
            continue
        plateau_deviation = max(
            abs(targets[current] - new_target) for current in plateau_indexes
        )
        if plateau_deviation > abs(amplitude) * 0.15:
            continue
        baseline_actual = median([actuals[current] for current in pre_indexes])
        fractions = [
            (actuals[current] - baseline_actual) / amplitude for current in post_indexes
        ]

        ten_time = _first_crossing_time(
            post_indexes, fractions, times, times[index], 0.1
        )
        ninety_time = _first_crossing_time(
            post_indexes, fractions, times, times[index], 0.9
        )
        rise_time = (
            max(0.0, ninety_time - ten_time)
            if ten_time is not None and ninety_time is not None
            else None
        )
        required_settle_samples = max(3, int(sample_rate * 0.2))
        settling_time = None
        tolerance = abs(amplitude) * 0.05
        for offset, current in enumerate(post_indexes):
            tail = post_indexes[offset : offset + required_settle_samples]
            if len(tail) < required_settle_samples:
                break
            if all(abs(actuals[item] - targets[item]) <= tolerance for item in tail):
                settling_time = times[current] - times[index]
                break
        steady_count = max(3, len(post_indexes) // 5)
        steady_indexes = post_indexes[-steady_count:]
        events.append(
            {
                "time_s": _round(times[index] - times[0], 3),
                "amplitude_deg_s": _round(amplitude),
                "rise_time_10_90_s": _round(rise_time, 3),
                "overshoot_pct": _round(max(0.0, (max(fractions) - 1.0) * 100.0), 2),
                "settling_time_5pct_s": _round(settling_time, 3),
                "steady_error_deg_s": _round(
                    sum(targets[item] - actuals[item] for item in steady_indexes)
                    / len(steady_indexes)
                ),
            }
        )
        if len(events) >= 50:
            break
    if not events:
        return {
            "available": False,
            "reason": "no isolated target-rate steps with stable pre/post windows were detected",
            "detection_threshold_deg_s": _round(threshold),
        }

    def aggregate(name: str) -> float | None:
        values = [event[name] for event in events if event[name] is not None]
        return _round(median(values), 3) if values else None

    return {
        "available": True,
        "event_count": len(events),
        "detection_threshold_deg_s": _round(threshold),
        "median": {
            "rise_time_10_90_s": aggregate("rise_time_10_90_s"),
            "overshoot_pct": aggregate("overshoot_pct"),
            "settling_time_5pct_s": aggregate("settling_time_5pct_s"),
            "steady_error_deg_s": aggregate("steady_error_deg_s"),
        },
        "events": events[:10],
    }


def _fft(values: list[complex]) -> list[complex]:
    length = len(values)
    output = list(values)
    target = 0
    for index in range(1, length):
        bit = length >> 1
        while target & bit:
            target ^= bit
            bit >>= 1
        target ^= bit
        if index < target:
            output[index], output[target] = output[target], output[index]
    size = 2
    while size <= length:
        root = cmath.exp(-2j * math.pi / size)
        half = size // 2
        for start in range(0, length, size):
            factor = 1 + 0j
            for offset in range(half):
                even = output[start + offset]
                odd = output[start + offset + half] * factor
                output[start + offset] = even + odd
                output[start + offset + half] = even - odd
                factor *= root
        size *= 2
    return output


def _longest_contiguous_slice(times: Sequence[float]) -> tuple[int, int, float] | None:
    steps = [
        times[index] - times[index - 1]
        for index in range(1, len(times))
        if times[index] > times[index - 1]
    ]
    if not steps:
        return None
    step = median(steps)
    best_start = current_start = 0
    best_end = 1
    for index in range(1, len(times)):
        if times[index] - times[index - 1] > step * 3.0 or times[index] <= times[index - 1]:
            if index - current_start > best_end - best_start:
                best_start, best_end = current_start, index
            current_start = index
    if len(times) - current_start > best_end - best_start:
        best_start, best_end = current_start, len(times)
    return best_start, best_end, step


def _uniform_signal(
    times: Sequence[float], values: Sequence[float], maximum: int = 4096
) -> tuple[list[float], float] | None:
    contiguous = _longest_contiguous_slice(times)
    if contiguous is None:
        return None
    start, end, step = contiguous
    available = end - start
    length = 1 << int(math.log2(min(available, maximum))) if available else 0
    if length < 64 or step <= 0:
        return None
    start = end - length
    segment_times = list(times[start:end])
    points = list(zip(segment_times, values[start:end], strict=True))
    uniform_start = segment_times[-1] - step * (length - 1)
    uniform = [
        _interpolate(points, uniform_start + index * step, step * 3.0)
        for index in range(length)
    ]
    if any(value is None for value in uniform):
        return None
    return [float(value) for value in uniform if value is not None], 1.0 / step


def _power_spectrum(values: Sequence[float], sample_rate: float) -> tuple[list[float], list[float]]:
    mean = sum(values) / len(values)
    window = [
        0.5 - 0.5 * math.cos(2 * math.pi * index / (len(values) - 1))
        for index in range(len(values))
    ]
    transformed = _fft(
        [complex((value - mean) * window[index], 0.0) for index, value in enumerate(values)]
    )
    normalization = sum(value * value for value in window) or 1.0
    half = len(values) // 2
    frequencies = [sample_rate * index / len(values) for index in range(half + 1)]
    power = [abs(transformed[index]) ** 2 / normalization for index in range(half + 1)]
    return frequencies, power


def _spectrum(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    times = [sample["time_s"] for sample in samples]
    errors = [sample["error"] for sample in samples]
    uniform = _uniform_signal(times, errors)
    if uniform is None:
        return {
            "available": False,
            "reason": "at least 64 contiguous, timestamped samples are required",
        }
    values, sample_rate = uniform
    frequencies, power = _power_spectrum(values, sample_rate)
    positive_power = power[1:]
    noise_floor = median(positive_power) if positive_power else 0.0
    candidates = [
        index
        for index in range(1, len(power) - 1)
        if power[index] >= power[index - 1] and power[index] > power[index + 1]
    ]
    candidates.sort(key=lambda index: power[index], reverse=True)
    peaks = []
    for index in candidates[:5]:
        ratio = power[index] / noise_floor if noise_floor > 0 else None
        peaks.append(
            {
                "frequency_hz": _round(frequencies[index], 3),
                "power": _round(power[index], 6),
                "snr_db": _round(10.0 * math.log10(ratio), 2) if ratio and ratio > 0 else None,
            }
        )
    bands = []
    nyquist = sample_rate / 2.0
    edges = sorted(
        {0.0, *(min(edge, nyquist) for edge in (5.0, 20.0, 50.0, 100.0)), nyquist}
    )
    total = sum(positive_power) or 1.0
    for lower, upper in zip(edges, edges[1:], strict=False):
        if upper <= lower:
            continue
        energy = sum(
            value
            for frequency, value in zip(frequencies, power, strict=True)
            if lower < frequency <= upper
        )
        bands.append(
            {
                "from_hz": lower,
                "to_hz": _round(upper, 3),
                "energy_ratio": _round(energy / total),
            }
        )
    return {
        "available": True,
        "window_samples": len(values),
        "sample_rate_hz": _round(sample_rate, 2),
        "frequency_resolution_hz": _round(sample_rate / len(values), 4),
        "nyquist_hz": _round(nyquist, 3),
        "dominant_peaks": peaks,
        "bands": bands,
    }


def _throttle_frequency_heatmap(samples: Sequence[dict[str, Any]]) -> dict[str, Any]:
    valid = [sample for sample in samples if sample.get("throttle") is not None]
    if len(valid) < 128 or len(valid) < len(samples) * 0.5:
        return {
            "available": False,
            "reason": "at least 128 samples and 50% throttle coverage are required",
            "throttle_coverage": _round(len(valid) / len(samples)) if samples else 0.0,
        }
    times = [sample["time_s"] for sample in valid]
    contiguous = _longest_contiguous_slice(times)
    if contiguous is None:
        return {"available": False, "reason": "no continuous throttle-aligned window"}
    start, end, step = contiguous
    valid = valid[start:end]
    if len(valid) < 128 or step <= 0:
        return {"available": False, "reason": "no continuous 128-sample throttle window"}
    if len(valid) > 8192:
        valid = valid[-8192:]
    window_size = 256 if len(valid) >= 512 else 128
    sample_rate = 1.0 / step
    bin_count = 6
    accumulators: list[list[float] | None] = [None] * bin_count
    window_counts = [0] * bin_count
    selected_indexes: list[int] | None = None
    frequencies: list[float] = []
    for offset in range(0, len(valid) - window_size + 1, window_size // 2):
        window_samples = valid[offset : offset + window_size]
        window_times = [sample["time_s"] for sample in window_samples]
        if max(
            window_times[index] - window_times[index - 1]
            for index in range(1, len(window_times))
        ) > step * 3.0:
            continue
        throttle = median([sample["throttle"] for sample in window_samples])
        throttle_bin = min(bin_count - 1, int(max(0.0, min(float(throttle), 1.0)) * bin_count))
        values = [sample["error"] for sample in window_samples]
        all_frequencies, power = _power_spectrum(values, sample_rate)
        if selected_indexes is None:
            stride = max(1, math.ceil((len(all_frequencies) - 1) / 48))
            selected_indexes = list(range(1, len(all_frequencies), stride))
            frequencies = [all_frequencies[index] for index in selected_indexes]
        selected_power = [power[index] for index in selected_indexes]
        if accumulators[throttle_bin] is None:
            accumulators[throttle_bin] = [0.0] * len(selected_power)
        for index, value in enumerate(selected_power):
            accumulators[throttle_bin][index] += value
        window_counts[throttle_bin] += 1
    if not any(window_counts):
        return {"available": False, "reason": "no valid spectrum windows"}
    averaged = [
        [value / window_counts[index] for value in accumulator]
        if accumulator is not None and window_counts[index]
        else None
        for index, accumulator in enumerate(accumulators)
    ]
    maximum_power = max(
        value for row in averaged if row is not None for value in row
    ) or 1.0
    matrix = [
        [
            _round(10.0 * math.log10(max(value / maximum_power, 1e-12)), 2)
            for value in row
        ]
        if row is not None
        else None
        for row in averaged
    ]
    return {
        "available": True,
        "sample_rate_hz": _round(sample_rate, 2),
        "throttle_bins": [
            {"from": _round(index / bin_count, 3), "to": _round((index + 1) / bin_count, 3)}
            for index in range(bin_count)
        ],
        "frequency_hz": [_round(value, 3) for value in frequencies],
        "relative_power_db": matrix,
        "window_counts": window_counts,
        "note": "0 dB is the strongest cell in this axis; rows without windows are null.",
    }


def analyze_pid_records(
    records: Iterable[dict[str, Any]], source: str = "in-memory"
) -> dict[str, Any]:
    firmware, axis_series, counts, limitations = _extract_pid_series(records)
    axes: dict[str, Any] = {}
    findings: list[dict[str, Any]] = []
    for axis in AXES:
        samples = axis_series[axis]
        if not samples:
            continue
        quality = _quality(samples)
        if not quality["usable"]:
            axes[axis] = {"quality": quality}
            findings.append(
                {
                    "axis": axis,
                    "severity": "warning",
                    "metric": "sample_count",
                    "value": quality["samples"],
                    "message": "Insufficient aligned samples for reliable PID metrics.",
                }
            )
            continue
        tracking = _tracking_metrics(samples)
        spectrum = _spectrum(samples)
        axes[axis] = {
            "quality": quality,
            "tracking": tracking,
            "controller_terms": _controller_terms(samples, firmware),
            "step_response": _detect_step_response(samples),
            "error_spectrum": spectrum,
            "throttle_frequency_heatmap": _throttle_frequency_heatmap(samples),
        }
        normalized_error = tracking["normalized_error_rms"]
        if normalized_error is not None and normalized_error > 0.25:
            findings.append(
                {
                    "axis": axis,
                    "severity": "warning",
                    "metric": "normalized_error_rms",
                    "value": normalized_error,
                    "message": "Rate tracking error RMS exceeds 25% of target RMS.",
                    "possible_causes": [
                        "controller tuning mismatch",
                        "actuator saturation or propulsion limits",
                        "airframe vibration or flexible structure",
                    ],
                }
            )
        if tracking["controller_limit_ratio"] > 0.05:
            findings.append(
                {
                    "axis": axis,
                    "severity": "warning",
                    "metric": "controller_limit_ratio",
                    "value": tracking["controller_limit_ratio"],
                    "message": (
                        "ArduPilot controller LIMIT flag is active in more than 5% of samples."
                    ),
                }
            )
        if spectrum.get("available") and spectrum["dominant_peaks"]:
            peak = spectrum["dominant_peaks"][0]
            if peak.get("snr_db") is not None and peak["snr_db"] >= 12.0:
                findings.append(
                    {
                        "axis": axis,
                        "severity": "info",
                        "metric": "dominant_error_frequency_hz",
                        "value": peak["frequency_hz"],
                        "message": "A dominant rate-error frequency is present; correlate it with "
                        "throttle and mechanical evidence before changing filters or gains.",
                    }
                )
    if not any(axis.get("tracking") for axis in axes.values()):
        raise LogAnalysisError(
            "rate-controller data was found but did not pass minimum data checks"
        )
    return {
        "schema_version": 1,
        "analysis_type": "rate_pid",
        "source": source,
        "firmware": firmware,
        "units": {"angular_rate": "deg/s", "time": "s", "throttle": "normalized_0_to_1"},
        "message_counts": dict(sorted(counts.items())),
        "axes": axes,
        "findings": findings,
        "limitations": limitations,
        "parameter_change_policy": (
            "This analyzer never derives or writes PID/filter values automatically. Review data "
            "quality, mechanical causes, firmware guidance, and controlled test evidence first."
        ),
    }


def _resolve_log(path_value: str | Path) -> tuple[Path, str, Iterable[dict[str, Any]]]:
    path = Path(path_value).expanduser().resolve()
    if not path.is_file():
        raise LogAnalysisError(f"log file does not exist: {path}")
    if path.stat().st_size == 0:
        raise LogAnalysisError("log file is empty")
    suffix = path.suffix.lower()
    if suffix in {".bin", ".log"}:
        records = _iter_mavlink(path)
    elif suffix == ".ulg":
        records = _iter_ulog(path)
    else:
        raise LogAnalysisError("PID analysis supports ArduPilot .bin/.log and PX4 .ulg files")
    return path, suffix, records


def analyze_pid_log(path_value: str | Path) -> dict[str, Any]:
    path, suffix, records = _resolve_log(path_value)
    result = analyze_pid_records(records, str(path))
    result["format"] = suffix.lstrip(".")
    result["size_bytes"] = path.stat().st_size
    return result


def _delta(candidate: float | None, baseline: float | None) -> dict[str, Any]:
    if candidate is None or baseline is None:
        return {"baseline": baseline, "candidate": candidate, "delta": None, "delta_pct": None}
    difference = candidate - baseline
    return {
        "baseline": baseline,
        "candidate": candidate,
        "delta": _round(difference),
        "delta_pct": _round(difference / abs(baseline) * 100.0, 2)
        if abs(baseline) > 1e-9
        else None,
    }


def compare_pid_results(baseline: dict[str, Any], candidate: dict[str, Any]) -> dict[str, Any]:
    if baseline.get("firmware") != candidate.get("firmware"):
        raise LogAnalysisError("PID comparison requires logs from the same firmware family")
    axes: dict[str, Any] = {}
    verdicts = []
    for axis in AXES:
        baseline_axis = baseline.get("axes", {}).get(axis, {})
        candidate_axis = candidate.get("axes", {}).get(axis, {})
        baseline_tracking = baseline_axis.get("tracking")
        candidate_tracking = candidate_axis.get("tracking")
        if not baseline_tracking or not candidate_tracking:
            continue
        rms = _delta(
            candidate_tracking.get("error_rms_deg_s"),
            baseline_tracking.get("error_rms_deg_s"),
        )
        mae = _delta(
            candidate_tracking.get("error_mae_deg_s"),
            baseline_tracking.get("error_mae_deg_s"),
        )
        limits = _delta(
            candidate_tracking.get("controller_limit_ratio"),
            baseline_tracking.get("controller_limit_ratio"),
        )
        rms_delta = rms["delta_pct"]
        verdict = "inconclusive"
        if rms_delta is not None and rms_delta <= -5.0:
            verdict = "improved"
        elif rms_delta is not None and rms_delta >= 5.0:
            verdict = "regressed"
        verdicts.append(verdict)
        axes[axis] = {
            "verdict": verdict,
            "tracking_error_rms_deg_s": rms,
            "tracking_error_mae_deg_s": mae,
            "controller_limit_ratio": limits,
        }
    if not axes:
        raise LogAnalysisError("baseline and candidate have no shared usable PID axes")
    has_improvement = any(verdict == "improved" for verdict in verdicts)
    has_regression = any(verdict == "regressed" for verdict in verdicts)
    if has_improvement and has_regression:
        overall = "mixed"
    elif has_regression:
        overall = "regressed"
    elif has_improvement:
        overall = "improved"
    else:
        overall = "inconclusive"
    return {
        "schema_version": 1,
        "analysis_type": "rate_pid_comparison",
        "overall_verdict": overall,
        "baseline": {"source": baseline.get("source"), "firmware": baseline.get("firmware")},
        "candidate": {"source": candidate.get("source"), "firmware": candidate.get("firmware")},
        "axes": axes,
        "interpretation": (
            "A 5% RMS threshold labels directional change, not flight safety. Compare equivalent "
            "maneuvers, payload, battery, weather, and logging profiles."
        ),
        "parameter_change_policy": (
            "Comparison is read-only and never changes flight-controller parameters."
        ),
    }


def compare_pid_logs(
    baseline_path: str | Path, candidate_path: str | Path
) -> dict[str, Any]:
    return compare_pid_results(analyze_pid_log(baseline_path), analyze_pid_log(candidate_path))
