"""Safe diagnostic service and action dispatcher."""

from __future__ import annotations

import math
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .backend import DEFAULT_CONNECTION, BackendError, PymavlinkBackend, VehicleBackend
from .change_sets import ChangeSetError, ChangeSetStore, utc_now, validate_parameter_name
from .log_analysis import LogAnalysisError, analyze_log
from .pid_analysis import analyze_pid_log, compare_pid_logs
from .rules import diagnose_parameters as run_parameter_rules


class ServiceError(ValueError):
    """A stable validation error returned to tool callers."""


def _same_value(first: float, second: float) -> bool:
    return math.isclose(float(first), float(second), rel_tol=1e-5, abs_tol=1e-5)


class DiagnosticService:
    """High-level safe operations for one vehicle connection."""

    def __init__(self, backend: VehicleBackend, store: ChangeSetStore | None = None):
        self.backend = backend
        self.store = store or ChangeSetStore()
        self._operation_lock = threading.RLock()

    @property
    def connection_string(self) -> str:
        return self.backend.connection_string

    def get_context(self) -> dict[str, Any]:
        return self.backend.get_context()

    def read_parameter(self, name: str) -> dict[str, Any]:
        name = validate_parameter_name(name)
        value = self.backend.read_parameter(name)
        if value is None:
            raise ServiceError(f"parameter {name} was not found")
        return {"name": name, "value": value}

    def search_parameters(self, query: str = "", limit: int = 100) -> dict[str, Any]:
        if not isinstance(query, str):
            raise ServiceError("query must be a string")
        if not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ServiceError("limit must be between 1 and 500")
        parameters = self.backend.list_parameters()
        normalized = query.strip().upper()
        matches = [
            {"name": name, "value": value}
            for name, value in parameters.items()
            if not normalized or normalized in name.upper()
        ]
        return {
            "query": query,
            "total_matches": len(matches),
            "truncated": len(matches) > limit,
            "parameters": matches[:limit],
        }

    def export_parameters(self) -> dict[str, Any]:
        context = self.backend.get_context()
        parameters = self.backend.list_parameters()
        payload = {
            "schema_version": 1,
            "exported_at": utc_now().isoformat(),
            "vehicle": context,
            "connection": self.connection_string,
            "parameter_count": len(parameters),
            "parameters": parameters,
        }
        path = self.store.save_parameter_export(payload)
        return {**payload, "saved_path": str(path)}

    def diagnose_parameters(self) -> dict[str, Any]:
        context = self.backend.get_context()
        parameters = self.backend.list_parameters()
        result = run_parameter_rules(parameters, str(context.get("autopilot", "Unknown")))
        result["vehicle"] = context
        return result

    def run_preflight(self, include_parameter_checks: bool = True) -> dict[str, Any]:
        result = self.backend.run_preflight()
        if include_parameter_checks:
            diagnosis = self.diagnose_parameters()
            for finding in diagnosis["findings"]:
                result["checks"].append(
                    {
                        "id": finding["rule_id"],
                        "status": "fail" if finding["severity"] == "blocker" else "warn",
                        "severity": finding["severity"],
                        "message": finding["message"],
                        "parameter": finding["parameter"],
                        "current_value": finding["current_value"],
                    }
                )
            result["parameter_diagnosis"] = diagnosis
        result["ready"] = not any(
            check.get("severity") == "blocker" for check in result["checks"]
        )
        return result

    def prepare_parameter_changes(self, proposed_changes: list[dict[str, Any]]) -> dict[str, Any]:
        if not isinstance(proposed_changes, list) or not proposed_changes:
            raise ServiceError("proposed_changes must be a non-empty list")
        if len(proposed_changes) > 20:
            raise ServiceError("a change set may contain at most 20 parameters")

        with self._operation_lock:
            context = self.backend.get_context()
            if context.get("armed"):
                raise ServiceError(
                    "parameter changes cannot be prepared while the vehicle is armed"
                )

            prepared: list[dict[str, Any]] = []
            names: set[str] = set()
            for item in proposed_changes:
                if not isinstance(item, dict):
                    raise ServiceError("each proposed change must be an object")
                name = validate_parameter_name(item.get("name"))
                if name in names:
                    raise ServiceError(f"duplicate parameter in change set: {name}")
                names.add(name)
                value = item.get("value")
                if isinstance(value, bool) or not isinstance(value, (int, float)):
                    raise ServiceError(f"new value for {name} must be numeric")
                value = float(value)
                if not math.isfinite(value):
                    raise ServiceError(f"new value for {name} must be finite")
                reason = item.get("reason")
                if not isinstance(reason, str) or len(reason.strip()) < 8:
                    raise ServiceError(f"a meaningful reason is required for {name}")
                old_value = self.backend.read_parameter(name)
                if old_value is None:
                    raise ServiceError(f"parameter {name} was not found")
                if _same_value(old_value, value):
                    raise ServiceError(f"parameter {name} already has value {value:g}")
                prepared.append(
                    {
                        "name": name,
                        "old_value": old_value,
                        "new_value": value,
                        "reason": reason.strip(),
                        "risk": item.get("risk", "requires_review"),
                    }
                )

            vehicle_identity = {
                key: context.get(key)
                for key in ("system_id", "component_id", "autopilot", "vehicle_type")
            }
            return self.store.create(self.connection_string, vehicle_identity, prepared)

    def _load_for_connection(self, change_set_id: str) -> dict[str, Any]:
        change_set = self.store.load(change_set_id)
        if change_set.get("connection") != self.connection_string:
            raise ServiceError("change set belongs to a different vehicle connection")
        return change_set

    def apply_parameter_changes(self, change_set_id: str, confirmation: str) -> dict[str, Any]:
        with self._operation_lock:
            change_set = self._load_for_connection(change_set_id)
            self.store.ensure_prepared(change_set)
            if confirmation != change_set["confirmation"]:
                raise ServiceError(
                    f"confirmation must exactly match: {change_set['confirmation']}"
                )
            context = self.backend.get_context()
            if context.get("armed"):
                raise ServiceError("parameter changes cannot be applied while the vehicle is armed")
            for key, expected in change_set["vehicle"].items():
                if expected is not None and context.get(key) != expected:
                    raise ServiceError(f"vehicle identity changed: {key}")

            for change in change_set["changes"]:
                current = self.backend.read_parameter(change["name"])
                if current is None or not _same_value(current, change["old_value"]):
                    raise ServiceError(
                        f"{change['name']} changed since preparation; prepare a new change set"
                    )

            snapshot = {
                "schema_version": 1,
                "change_set_id": change_set_id,
                "created_at": utc_now().isoformat(),
                "vehicle": change_set["vehicle"],
                "parameters": {
                    change["name"]: change["old_value"] for change in change_set["changes"]
                },
            }
            snapshot_path = self.store.save_snapshot(snapshot)
            change_set["snapshot_path"] = str(snapshot_path)
            change_set["apply_started_at"] = utc_now().isoformat()
            self.store.save(change_set)

            applied: list[dict[str, Any]] = []
            try:
                for change in change_set["changes"]:
                    result = self.backend.write_parameter(change["name"], change["new_value"])
                    applied.append(result)
                    if not result.get("verified"):
                        raise BackendError(
                            result.get("error", f"write verification failed for {change['name']}")
                        )
            except Exception as exc:
                rollback_results: list[dict[str, Any]] = []
                for change in reversed(change_set["changes"][: len(applied)]):
                    try:
                        rollback_results.append(
                            self.backend.write_parameter(change["name"], change["old_value"])
                        )
                    except Exception as rollback_error:
                        rollback_results.append(
                            {
                                "name": change["name"],
                                "requested": change["old_value"],
                                "verified": False,
                                "error": f"rollback failed: {rollback_error}",
                            }
                        )
                rollback_verified = all(
                    result.get("verified") for result in rollback_results
                )
                change_set.update(
                    {
                        "status": "failed_rolled_back" if rollback_verified else "rollback_failed",
                        "failure": str(exc),
                        "applied_results": applied,
                        "automatic_rollback": rollback_results,
                        "finished_at": utc_now().isoformat(),
                    }
                )
                self.store.save(change_set)
                return {
                    "ok": False,
                    "change_set_id": change_set_id,
                    "status": change_set["status"],
                    "error": str(exc),
                    "automatic_rollback": rollback_results,
                }

            change_set.update(
                {
                    "status": "applied",
                    "applied_results": applied,
                    "finished_at": utc_now().isoformat(),
                    "rollback_confirmation": f"ROLLBACK {change_set_id}",
                }
            )
            self.store.save(change_set)
            return {
                "ok": True,
                "change_set_id": change_set_id,
                "status": "applied",
                "results": applied,
                "snapshot_path": str(snapshot_path),
                "rollback_confirmation": change_set["rollback_confirmation"],
            }

    def verify_parameter_changes(self, change_set_id: str) -> dict[str, Any]:
        change_set = self._load_for_connection(change_set_id)
        expected_field = "old_value" if change_set.get("status") == "rolled_back" else "new_value"
        results = []
        for change in change_set["changes"]:
            actual = self.backend.read_parameter(change["name"])
            expected = change[expected_field]
            results.append(
                {
                    "name": change["name"],
                    "expected": expected,
                    "actual": actual,
                    "verified": actual is not None and _same_value(actual, expected),
                }
            )
        return {
            "change_set_id": change_set_id,
            "status": change_set.get("status"),
            "verified": all(item["verified"] for item in results),
            "results": results,
        }

    def rollback_parameter_changes(self, change_set_id: str, confirmation: str) -> dict[str, Any]:
        with self._operation_lock:
            change_set = self._load_for_connection(change_set_id)
            if change_set.get("status") != "applied":
                raise ServiceError("only an applied change set can be rolled back")
            expected = change_set.get("rollback_confirmation", f"ROLLBACK {change_set_id}")
            if confirmation != expected:
                raise ServiceError(f"confirmation must exactly match: {expected}")
            context = self.backend.get_context()
            if context.get("armed"):
                raise ServiceError(
                    "parameter changes cannot be rolled back while the vehicle is armed"
                )

            for change in change_set["changes"]:
                current = self.backend.read_parameter(change["name"])
                if current is None or not _same_value(current, change["new_value"]):
                    raise ServiceError(
                        f"{change['name']} no longer matches the applied value; "
                        "manual review required"
                    )

            results = []
            for change in reversed(change_set["changes"]):
                try:
                    results.append(
                        self.backend.write_parameter(change["name"], change["old_value"])
                    )
                except Exception as exc:
                    results.append(
                        {
                            "name": change["name"],
                            "requested": change["old_value"],
                            "verified": False,
                            "error": f"rollback failed: {exc}",
                        }
                    )
            verified = all(result.get("verified") for result in results)
            change_set["status"] = "rolled_back" if verified else "rollback_failed"
            change_set["rollback_results"] = results
            change_set["rolled_back_at"] = utc_now().isoformat()
            self.store.save(change_set)
            return {
                "ok": verified,
                "change_set_id": change_set_id,
                "status": change_set["status"],
                "results": results,
            }


class ServiceRegistry:
    """Persistent services keyed by MAVLink connection string."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        backend_factory: Callable[[str], VehicleBackend] = PymavlinkBackend,
    ):
        self.store = ChangeSetStore(data_dir)
        self.backend_factory = backend_factory
        self._services: dict[str, DiagnosticService] = {}
        self._lock = threading.RLock()

    def get(self, connection: str = DEFAULT_CONNECTION) -> DiagnosticService:
        if not isinstance(connection, str) or not connection.strip():
            raise ServiceError("connection must be a non-empty string")
        with self._lock:
            if connection not in self._services:
                self._services[connection] = DiagnosticService(
                    self.backend_factory(connection), self.store
                )
            return self._services[connection]

    def close(self) -> None:
        with self._lock:
            for service in self._services.values():
                service.backend.close()
            self._services.clear()


SAFE_ACTIONS = {
    "get_context",
    "preflight",
    "read_param",
    "search_params",
    "export_params",
    "diagnose_params",
    "analyze_log",
    "analyze_pid_log",
    "compare_pid_logs",
    "prepare_param_changes",
    "apply_param_changes",
    "verify_param_changes",
    "rollback_param_changes",
}


def dispatch_request(request: dict[str, Any], registry: ServiceRegistry) -> dict[str, Any]:
    if not isinstance(request, dict):
        return {"ok": False, "code": "BAD_REQUEST", "error": "request must be a JSON object"}
    action = request.get("action")
    if action not in SAFE_ACTIONS:
        return {
            "ok": False,
            "code": "UNKNOWN_ACTION",
            "error": f"unsupported or unsafe action: {action!r}",
            "available_actions": sorted(SAFE_ACTIONS),
        }
    try:
        if action == "analyze_log":
            return {"ok": True, "data": analyze_log(request.get("path", ""))}
        if action == "analyze_pid_log":
            return {"ok": True, "data": analyze_pid_log(request.get("path", ""))}
        if action == "compare_pid_logs":
            return {
                "ok": True,
                "data": compare_pid_logs(
                    request.get("baseline_path", ""), request.get("candidate_path", "")
                ),
            }

        service = registry.get(request.get("connect", DEFAULT_CONNECTION))
        if action == "get_context":
            data = service.get_context()
        elif action == "preflight":
            data = service.run_preflight(request.get("include_parameter_checks", True))
        elif action == "read_param":
            data = service.read_parameter(request.get("name"))
        elif action == "search_params":
            data = service.search_parameters(request.get("query", ""), request.get("limit", 100))
        elif action == "export_params":
            data = service.export_parameters()
        elif action == "diagnose_params":
            data = service.diagnose_parameters()
        elif action == "prepare_param_changes":
            data = service.prepare_parameter_changes(request.get("changes"))
        elif action == "apply_param_changes":
            data = service.apply_parameter_changes(
                request.get("change_set_id", ""), request.get("confirmation", "")
            )
        elif action == "verify_param_changes":
            data = service.verify_parameter_changes(request.get("change_set_id", ""))
        elif action == "rollback_param_changes":
            data = service.rollback_parameter_changes(
                request.get("change_set_id", ""), request.get("confirmation", "")
            )
        else:  # pragma: no cover - SAFE_ACTIONS and dispatch stay in one module
            raise ServiceError(f"action {action} is not implemented")
        if isinstance(data, dict) and data.get("ok") is False:
            return {
                "ok": False,
                "code": "OPERATION_FAILED",
                "error": data.get("error", f"{action} did not complete successfully"),
                "data": data,
            }
        return {"ok": True, "data": data}
    except (BackendError, ChangeSetError, LogAnalysisError, ServiceError, OSError) as exc:
        return {"ok": False, "code": type(exc).__name__.upper(), "error": str(exc)}
    except Exception as exc:  # safety boundary: tools always return JSON
        return {
            "ok": False,
            "code": "INTERNAL_ERROR",
            "error": f"{type(exc).__name__}: {exc}",
        }
