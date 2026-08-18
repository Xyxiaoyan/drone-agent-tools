"""Persistent, auditable parameter change sets."""

from __future__ import annotations

import json
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

PARAMETER_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]{0,31}$")
CHANGE_SET_TTL = timedelta(minutes=30)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def default_data_dir() -> Path:
    configured = os.environ.get("DRONE_AGENT_DATA_DIR")
    return Path(configured).expanduser() if configured else Path.home() / ".drone-agent"


class ChangeSetError(ValueError):
    """A validation or state-transition failure."""


class ChangeSetStore:
    """File-backed store that survives bridge and Agent process restarts."""

    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()
        self.change_dir = self.data_dir / "change-sets"
        self.snapshot_dir = self.data_dir / "snapshots"
        self.export_dir = self.data_dir / "parameter-exports"
        self.change_dir.mkdir(parents=True, exist_ok=True)
        self.snapshot_dir.mkdir(parents=True, exist_ok=True)
        self.export_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, change_set_id: str) -> Path:
        if not re.fullmatch(r"chg_[0-9a-f]{12}", change_set_id):
            raise ChangeSetError("invalid change_set_id")
        return self.change_dir / f"{change_set_id}.json"

    @staticmethod
    def _atomic_write(path: Path, payload: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent, text=True)
        try:
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                json.dump(payload, stream, ensure_ascii=False, indent=2, sort_keys=True)
                stream.write("\n")
            os.replace(temp_name, path)
        finally:
            if os.path.exists(temp_name):
                os.unlink(temp_name)

    def create(
        self,
        connection: str,
        vehicle: dict[str, Any],
        changes: list[dict[str, Any]],
    ) -> dict[str, Any]:
        created = utc_now()
        change_set_id = f"chg_{uuid4().hex[:12]}"
        payload = {
            "schema_version": 1,
            "change_set_id": change_set_id,
            "status": "prepared",
            "connection": connection,
            "vehicle": vehicle,
            "created_at": created.isoformat(),
            "expires_at": (created + CHANGE_SET_TTL).isoformat(),
            "changes": changes,
            "confirmation": f"APPLY {change_set_id}",
        }
        self.save(payload)
        return payload

    def load(self, change_set_id: str) -> dict[str, Any]:
        path = self._path(change_set_id)
        if not path.exists():
            raise ChangeSetError(f"change set {change_set_id} was not found")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ChangeSetError(f"change set {change_set_id} cannot be read: {exc}") from exc
        if data.get("change_set_id") != change_set_id:
            raise ChangeSetError("change set identity mismatch")
        return data

    def save(self, payload: dict[str, Any]) -> None:
        self._atomic_write(self._path(payload["change_set_id"]), payload)

    def save_snapshot(self, payload: dict[str, Any]) -> Path:
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        path = self.snapshot_dir / f"{stamp}_{payload['change_set_id']}.json"
        self._atomic_write(path, payload)
        return path

    def save_parameter_export(self, payload: dict[str, Any]) -> Path:
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        path = self.export_dir / f"parameters_{stamp}_{uuid4().hex[:6]}.json"
        self._atomic_write(path, payload)
        return path

    @staticmethod
    def ensure_prepared(change_set: dict[str, Any]) -> None:
        if change_set.get("status") != "prepared":
            raise ChangeSetError(
                f"change set is {change_set.get('status', 'unknown')}, not prepared"
            )
        expires_at = datetime.fromisoformat(change_set["expires_at"])
        if utc_now() >= expires_at:
            raise ChangeSetError("change set has expired; prepare a new one")


def validate_parameter_name(name: Any) -> str:
    if not isinstance(name, str):
        raise ChangeSetError("parameter name must be a string")
    name = name.strip().upper()
    if not PARAMETER_NAME_RE.fullmatch(name):
        raise ChangeSetError(f"invalid parameter name: {name!r}")
    return name
