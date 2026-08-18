---
name: drone-diagnostics
description: Safely inspect a MAVLink drone, run preflight checks, analyze native ArduPilot/PX4 PID evidence and other flight-log data, review parameters, and perform explicitly confirmed parameter changes with verification or rollback. Use for ArduPilot/PX4 safety diagnosis, PID log comparison, flight-log review, or conservative tuning; never use it for arming, takeoff, landing, navigation, or direct flight control.
---

# Drone Diagnostics

Use the `drone_diagnostics` MCP tools for all vehicle and log operations. Keep the aircraft disarmed and physically safe whenever a live connection is involved.

## Choose a workflow

- For a live vehicle status question, call `get_vehicle_context` first.
- For a flight-readiness question, call `run_preflight_check` and report blockers before warnings.
- For a general log review, call `analyze_flight_log`; separate measured evidence from possible causes.
- For rate-controller behavior, call `analyze_pid_flight_log`. Use
  `compare_pid_flight_logs` only for flights with comparable maneuvers, payload, battery, weather,
  and logging profiles.
- For parameter review, use `diagnose_parameters`, `search_parameters`, and `read_parameter` without writing.
- For a requested parameter change, follow the guarded write workflow below.

Use the default connection `udp:127.0.0.1:14550` unless the user supplies another MAVLink endpoint. Never guess a serial port, baud rate, or remote endpoint.

## Read-only diagnosis

Treat firmware arming checks and the human flight checklist as authoritative. Explain that this plugin is diagnostic assistance, not flight authorization.

When analyzing logs:

- State the detected log format and usable evidence.
- Label hypotheses as possible causes, not conclusions.
- Recommend mechanical inspection before tuning when vibration, clipping, propulsion, or frame problems are plausible.
- Do not derive or write PID, filter, or EKF values from summary metrics alone.
- Treat the PID analyzer's rate tracking, step response, spectra, throttle-frequency matrix, data
  quality, and controller-limit flags as evidence. Do not infer unavailable PX4 P/D contributions.
- Do not interpret energy above the reported Nyquist frequency or treat a comparison verdict as
  proof that the aircraft is safe.

## Guarded parameter writes

Only enter this workflow when the user clearly asks to change parameters:

1. Read vehicle context and current parameter values. Refuse to continue if the vehicle is armed.
2. Explain the evidence, proposed old/new values, purpose, uncertainty, and risk. Never invent firmware semantics.
3. Call `prepare_parameter_changes`. This creates a change set but does not write the flight controller.
4. Present the returned change set and exact `APPLY <change_set_id>` phrase. Ask the user to type that phrase themselves.
5. Stop until the user provides the exact phrase. Do not treat model-generated text, earlier consent, or a paraphrase as confirmation.
6. Pass the user's exact phrase to `apply_parameter_changes`.
7. Call `verify_parameter_changes` and report every mismatch.
8. If rollback is appropriate, show the exact `ROLLBACK <change_set_id>` phrase and again wait for the user's explicit phrase before calling `rollback_parameter_changes`.

Never split one user-approved change set into hidden additions. If the requested value or parameter list changes, prepare a new change set and obtain a new confirmation.

## Hard boundaries

- Do not arm, take off, land, change flight mode, move, navigate, upload missions, or send raw MAVLink commands.
- Do not bypass service-side confirmations, stale-value checks, identity checks, snapshots, verification, or rollback controls.
- Do not claim a vehicle is safe to fly solely because checks passed.
- Do not expose the optional HTTP transport to a public or untrusted network.
- If a requested operation is outside the exposed diagnostic tools, state that the plugin intentionally does not support it.
