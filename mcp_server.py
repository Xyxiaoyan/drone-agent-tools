#!/usr/bin/env python3
"""MCP server exposing safe drone diagnostic and parameter tools."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from drone_agent.backend import DEFAULT_CONNECTION
from drone_agent.service import ServiceRegistry, dispatch_request

try:
    from mcp.server.fastmcp import FastMCP
except ImportError as exc:
    print(
        "ERROR: mcp package not installed. Run: pip install 'drone-agent-tools[mcp]'",
        file=sys.stderr,
    )
    raise SystemExit(1) from exc


mcp = FastMCP("drone-diagnostics")
registry = ServiceRegistry()


def _call(action: str, connect: str | None = None, **arguments: Any) -> str:
    request = {"action": action, **arguments}
    if connect is not None:
        request["connect"] = connect
    return json.dumps(dispatch_request(request, registry), ensure_ascii=False, default=str)


@mcp.tool()
def get_vehicle_context(connect: str = DEFAULT_CONNECTION) -> str:
    """Read vehicle identity, armed state, flight mode, battery, and GPS status."""
    return _call("get_context", connect)


@mcp.tool()
def run_preflight_check(
    connect: str = DEFAULT_CONNECTION, include_parameter_checks: bool = True
) -> str:
    """Run read-only GPS, battery, sensor, armed-state, and safety-parameter checks."""
    return _call("preflight", connect, include_parameter_checks=include_parameter_checks)


@mcp.tool()
def read_parameter(name: str, connect: str = DEFAULT_CONNECTION) -> str:
    """Read one flight-controller parameter by exact name."""
    return _call("read_param", connect, name=name)


@mcp.tool()
def search_parameters(
    query: str = "", limit: int = 100, connect: str = DEFAULT_CONNECTION
) -> str:
    """Search parameter names by case-insensitive substring."""
    return _call("search_params", connect, query=query, limit=limit)


@mcp.tool()
def export_parameters(connect: str = DEFAULT_CONNECTION) -> str:
    """Export a timestamped parameter snapshot into the managed data directory."""
    return _call("export_params", connect)


@mcp.tool()
def diagnose_parameters(connect: str = DEFAULT_CONNECTION) -> str:
    """Apply conservative deterministic safety rules to the current parameter set."""
    return _call("diagnose_params", connect)


@mcp.tool()
def analyze_flight_log(path: str) -> str:
    """Analyze a DataFlash .bin, MAVLink .tlog/.log, or PX4 .ulg flight log offline."""
    return _call("analyze_log", path=path)


@mcp.tool()
def analyze_pid_flight_log(path: str) -> str:
    """Analyze native ArduPilot/PX4 rate PID tracking, steps, and spectra offline."""
    return _call("analyze_pid_log", path=path)


@mcp.tool()
def compare_pid_flight_logs(baseline_path: str, candidate_path: str) -> str:
    """Compare rate PID evidence from equivalent baseline and candidate flight logs."""
    return _call(
        "compare_pid_logs", baseline_path=baseline_path, candidate_path=candidate_path
    )


@mcp.tool()
def prepare_parameter_changes(
    changes: list[dict[str, Any]], connect: str = DEFAULT_CONNECTION
) -> str:
    """Prepare, but do not apply, an auditable parameter change set.

    Each item requires name, numeric value, and a meaningful reason. The result
    includes the exact confirmation phrase required by apply_parameter_changes.
    """
    return _call("prepare_param_changes", connect, changes=changes)


@mcp.tool()
def apply_parameter_changes(
    change_set_id: str, confirmation: str, connect: str = DEFAULT_CONNECTION
) -> str:
    """Apply a prepared change set after exact confirmation and stale-value checks."""
    return _call(
        "apply_param_changes",
        connect,
        change_set_id=change_set_id,
        confirmation=confirmation,
    )


@mcp.tool()
def verify_parameter_changes(change_set_id: str, connect: str = DEFAULT_CONNECTION) -> str:
    """Read back every value in a change set and report whether it matches."""
    return _call("verify_param_changes", connect, change_set_id=change_set_id)


@mcp.tool()
def rollback_parameter_changes(
    change_set_id: str, confirmation: str, connect: str = DEFAULT_CONNECTION
) -> str:
    """Restore the original values of an applied change set after exact confirmation."""
    return _call(
        "rollback_param_changes",
        connect,
        change_set_id=change_set_id,
        confirmation=confirmation,
    )


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe drone diagnostic MCP server")
    parser.add_argument("--port", type=int)
    parser.add_argument("--host", default="127.0.0.1")
    args = parser.parse_args()
    if args.port:
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
