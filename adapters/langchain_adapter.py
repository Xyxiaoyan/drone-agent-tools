#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LangChain 适配器示例
====================

用法：
    from adapters.langchain_adapter import build_drone_tools
    tools = build_drone_tools()
    agent = create_react_agent(llm, tools, prompt)

依赖：
    pip install langchain langchain-openai pymavlink
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from langchain_core.tools import tool  # noqa: E402

from adapters.generic import call_tool, load_manifest  # noqa: E402


def build_drone_tools() -> list:
    """从 manifest.json 动态生成 LangChain @tool 列表。

    每个 manifest 工具 → 一个 LangChain tool，docstring 取自
    manifest description，执行统一走 generic.call_tool()。
    """
    manifest = load_manifest()
    tools = []

    for entry in manifest["tools"]:
        fn = entry["function"]
        name = fn["name"]
        desc = fn["description"]
        props = fn.get("parameters", {}).get("properties", {})
        required = fn.get("parameters", {}).get("required", [])

        param_docs = "\n".join(
            f"    {p}: {info.get('type', 'any')} — {info.get('description', '')}"
            for p, info in props.items()
        )
        if param_docs:
            param_docs = "\nArgs:\n" + param_docs

        # 闭包捕获 name
        def _make(tool_name):
            def _run(**kwargs) -> str:
                import json
                result = call_tool(tool_name, kwargs)
                return json.dumps(result, ensure_ascii=False)
            return _run

        fn_impl = _make(name)
        fn_impl.__name__ = name
        fn_impl.__doc__ = f"{desc}{param_docs}"

        tools.append(tool(fn_impl, return_direct=False))

    return tools


if __name__ == "__main__":
    # 快速自检：打印生成的工具
    for t in build_drone_tools():
        req = getattr(t, "args", {})
        print(f"- {t.name}: required={list(req.keys())[:3]}...")
