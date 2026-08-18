"""OpenAI-compatible tool schemas and an in-process execution adapter."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

from drone_agent.service import ServiceRegistry, dispatch_request

ROOT = Path(__file__).resolve().parent.parent
SOURCE_MANIFEST_PATH = ROOT / "manifest.json"
TARGET_MANIFEST_PATH = ROOT / "share" / "drone-agent-tools" / "manifest.json"
INSTALLED_MANIFEST_PATH = Path(sys.prefix) / "share" / "drone-agent-tools" / "manifest.json"
_registry: ServiceRegistry | None = None


def manifest_path() -> Path:
    for candidate in (
        SOURCE_MANIFEST_PATH,
        TARGET_MANIFEST_PATH,
        INSTALLED_MANIFEST_PATH,
    ):
        if candidate.is_file():
            return candidate
    raise FileNotFoundError("drone-agent-tools manifest.json is not installed")


def default_registry() -> ServiceRegistry:
    global _registry
    if _registry is None:
        _registry = ServiceRegistry()
    return _registry


def load_manifest() -> dict[str, Any]:
    return json.loads(manifest_path().read_text(encoding="utf-8"))


def get_openai_tools() -> list[dict[str, Any]]:
    """Return tools for OpenAI-compatible function-calling APIs."""
    return load_manifest()["tools"]


def call_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    """Execute a manifest tool through the persistent diagnostic service."""
    if not isinstance(arguments, dict):
        return {"ok": False, "code": "BAD_REQUEST", "error": "arguments must be an object"}
    entry = next(
        (
            item
            for item in load_manifest()["tools"]
            if item["function"]["name"] == tool_name
        ),
        None,
    )
    if entry is None:
        return {"ok": False, "code": "UNKNOWN_TOOL", "error": f"unknown tool: {tool_name}"}
    request = dict(arguments)
    request["action"] = entry["function"]["x-action"]
    return dispatch_request(request, default_registry())
