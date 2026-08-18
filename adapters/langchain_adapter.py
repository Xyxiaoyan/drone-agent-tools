"""LangChain StructuredTool adapter generated from ``manifest.json``."""

from __future__ import annotations

import json
from typing import Any

from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from adapters.generic import call_tool, load_manifest

JSON_TYPES: dict[str, Any] = {
    "string": str,
    "number": float,
    "integer": int,
    "boolean": bool,
    "object": dict[str, Any],
    "array": list[dict[str, Any]],
}


def _argument_model(tool_name: str, schema: dict[str, Any]) -> type:
    required = set(schema.get("required", []))
    fields: dict[str, Any] = {}
    for name, definition in schema.get("properties", {}).items():
        annotation = JSON_TYPES.get(definition.get("type", "object"), Any)
        default = ... if name in required else definition.get("default", None)
        fields[name] = (
            annotation,
            Field(default=default, description=definition.get("description", "")),
        )
    return create_model(f"{tool_name.title().replace('_', '')}Input", **fields)


def build_drone_tools() -> list[StructuredTool]:
    tools: list[StructuredTool] = []
    for entry in load_manifest()["tools"]:
        function = entry["function"]
        tool_name = function["name"]

        def make_runner(name: str):
            def run(**kwargs: Any) -> str:
                return json.dumps(call_tool(name, kwargs), ensure_ascii=False, default=str)

            return run

        tools.append(
            StructuredTool.from_function(
                func=make_runner(tool_name),
                name=tool_name,
                description=function["description"],
                args_schema=_argument_model(tool_name, function["parameters"]),
                return_direct=False,
            )
        )
    return tools
