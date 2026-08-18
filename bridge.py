#!/usr/bin/env python3
"""Framework-independent JSON bridge for safe drone diagnostics.

One-shot mode accepts one JSON object from stdin. ``--serve`` accepts newline-
delimited JSON and keeps MAVLink sessions alive across requests.
"""

from __future__ import annotations

import argparse
import json
import sys
from typing import Any

from drone_agent.service import ServiceRegistry, dispatch_request

_registry: ServiceRegistry | None = None


def default_registry() -> ServiceRegistry:
    global _registry
    if _registry is None:
        _registry = ServiceRegistry()
    return _registry


def handle_request(
    request: dict[str, Any], registry: ServiceRegistry | None = None
) -> dict[str, Any]:
    return dispatch_request(request, registry or default_registry())


def read_stdin_robust() -> str:
    data = sys.stdin.buffer.read()
    if not data:
        return ""
    for encoding in ("utf-8-sig", "utf-8", "utf-16", "gbk"):
        try:
            text = data.decode(encoding)
        except UnicodeError:
            continue
        if "\x00" not in text:
            return text.strip()
    return data.decode("utf-8", errors="replace").strip().lstrip("\ufeff")


def parse_request(raw: str) -> dict[str, Any]:
    try:
        request = json.loads(raw)
    except json.JSONDecodeError as exc:
        return {"_parse_error": f"JSON parsing failed: {exc}"}
    if not isinstance(request, dict):
        return {"_parse_error": "request must be a JSON object"}
    return request


def emit(payload: dict[str, Any]) -> None:
    print(json.dumps(payload, ensure_ascii=False, default=str), flush=True)


def serve_lines(registry: ServiceRegistry) -> None:
    for raw in sys.stdin:
        raw = raw.strip().lstrip("\ufeff")
        if not raw:
            continue
        request = parse_request(raw)
        if "_parse_error" in request:
            emit({"ok": False, "code": "INVALID_JSON", "error": request["_parse_error"]})
        else:
            emit(handle_request(request, registry))


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe drone diagnostic JSON bridge")
    parser.add_argument("--request", help="JSON request; defaults to stdin")
    parser.add_argument(
        "--serve",
        action="store_true",
        help="read newline-delimited requests and keep sessions alive",
    )
    parser.add_argument("--connect", help="default connection when request omits connect")
    args = parser.parse_args()

    registry = default_registry()
    if args.serve:
        serve_lines(registry)
        return

    raw = args.request.strip().lstrip("\ufeff") if args.request else read_stdin_robust()
    if not raw:
        emit({"ok": False, "code": "EMPTY_REQUEST", "error": "request is empty"})
        raise SystemExit(1)
    request = parse_request(raw)
    if "_parse_error" in request:
        emit({"ok": False, "code": "INVALID_JSON", "error": request["_parse_error"]})
        raise SystemExit(1)
    if args.connect and "connect" not in request:
        request["connect"] = args.connect
    emit(handle_request(request, registry))


if __name__ == "__main__":
    main()
