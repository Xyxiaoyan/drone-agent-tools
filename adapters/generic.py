#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
通用适配器：从 manifest.json 动态生成任意框架的工具集
====================================================

manifest.json 使用 OpenAI function calling 格式（事实上的通用标准），
本模块提供：

  - load_manifest()        读取工具清单
  - get_openai_tools()     OpenAI / vLLM / DeepSeek / 通义等 OpenAI 兼容 API
  - call_tool()            统一执行入口（subprocess 调 bridge.py）

适配新框架时只需：加载 manifest → 把工具 schema 转成该框架格式 →
LLM 决策后用 call_tool() 执行。
"""

import json
import os
import subprocess
import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(_HERE)  # adapters/ 的上一级（包根目录）
BRIDGE_PATH = os.path.join(_ROOT, "bridge.py")
MANIFEST_PATH = os.path.join(_ROOT, "manifest.json")

# 与 manifest.json 中 dangerous 工具保持一致：这些工具必须 confirm=true
_DANGEROUS_TOOL_NAMES = {
    "drone_arm", "drone_takeoff", "drone_land", "drone_rtl",
    "drone_goto", "drone_set_mode", "drone_write_param", "drone_raw_command",
}


def load_manifest() -> dict:
    with open(MANIFEST_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def get_openai_tools() -> list:
    """返回 OpenAI function calling 格式的 tools 列表。

    兼容一切走 OpenAI Chat Completions 协议的服务：
    OpenAI 官方、Azure OpenAI、DeepSeek、通义千问、智谱、vLLM、Ollama 等。
    """
    return load_manifest()["tools"]


def is_dangerous(tool_name: str) -> bool:
    return tool_name in _DANGEROUS_TOOL_NAMES


def call_tool(tool_name: str, arguments: dict) -> dict:
    """执行工具：tool_name 如 'drone_takeoff'，arguments 为参数 dict。

    内部把 OpenAI 风格参数转换成 bridge.py 的请求 JSON（通过
    manifest 的 x-action 映射），subprocess 调用并解析单行 JSON 响应。
    """
    manifest = load_manifest()
    entry = next((t for t in manifest["tools"]
                  if t["function"]["name"] == tool_name), None)
    if entry is None:
        return {"ok": False, "error": f"unknown tool: {tool_name}"}

    action = entry["function"].get("x-action")
    if not action:
        return {"ok": False, "error": f"tool {tool_name} missing x-action"}

    request = dict(arguments)
    request["action"] = action

    # 安全闸门：危险工具必须带 confirm=true
    if is_dangerous(tool_name) and not arguments.get("confirm"):
        return {
            "ok": False,
            "code": "NEEDS_CONFIRMATION",
            "error": (f"{tool_name} 是危险操作，需要用户确认后传入 "
                      f"confirm=true 才能执行"),
        }

    proc = subprocess.run(
        [sys.executable, BRIDGE_PATH],
        input=json.dumps(request),
        capture_output=True, text=True, timeout=60,
    )
    out = proc.stdout.strip()
    if not out:
        return {"ok": False, "code": "BRIDGE_NO_OUTPUT",
                "stderr": proc.stderr[-500:]}
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"ok": False, "code": "BRIDGE_BAD_OUTPUT", "raw": out}


# ---------------------------------------------------------------------------
# OpenAI Assistants / Chat Completions 消费示例（可直接运行的演示）
# ---------------------------------------------------------------------------

def demo_manual_loop():
    """演示：不走 LLM，手动调用工具的完整流程。"""
    print("=== drone_get_info ===")
    print(json.dumps(call_tool("drone_get_info", {}), ensure_ascii=False, indent=2))

    print("\n=== drone_preflight ===")
    print(json.dumps(call_tool("drone_preflight", {}), ensure_ascii=False, indent=2))

    print("\n=== 未确认的 takeoff（应被拒绝）===")
    print(json.dumps(call_tool("drone_takeoff", {"alt_m": 10}),
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    demo_manual_loop()
