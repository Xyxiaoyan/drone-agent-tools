#!/usr/bin/env python3
"""Synchronize the standalone Codex plugin runtime with the main package."""

from __future__ import annotations

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
PLUGIN_RUNTIME = REPO_ROOT / "plugins" / "drone-agent-tools" / "runtime"
RUNTIME_FILES = (
    Path("mcp_server.py"),
    Path("drone_agent/__init__.py"),
    Path("drone_agent/backend.py"),
    Path("drone_agent/change_sets.py"),
    Path("drone_agent/log_analysis.py"),
    Path("drone_agent/pid_analysis.py"),
    Path("drone_agent/rules.py"),
    Path("drone_agent/service.py"),
)


def main() -> None:
    for relative_path in RUNTIME_FILES:
        source = REPO_ROOT / relative_path
        destination = PLUGIN_RUNTIME / relative_path
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)
        print(f"synced {relative_path.as_posix()}")


if __name__ == "__main__":
    main()
