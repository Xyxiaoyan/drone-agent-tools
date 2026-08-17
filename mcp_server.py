#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
无人机调试 MCP 服务器
=====================

基于 Model Context Protocol (MCP) 的无人机控制工具服务器。
任何支持 MCP 的客户端（Claude Desktop / Cursor / Trae / Continue / Cline ...）
都可直接挂载使用，无需任何框架适配代码。

依赖：
    pip install pymavlink mcp

运行：
    python mcp_server.py                    # stdio 模式（客户端拉起）
    python mcp_server.py --port 8800        # SSE/HTTP 模式（远程访问）

客户端配置示例（Claude Desktop / Claude Code 的 mcpServers）：
    {
      "mcpServers": {
        "drone": {
          "command": "python",
          "args": ["C:/path/to/drone-agent-tools/mcp_server.py"]
        }
      }
    }

所有工具的执行逻辑复用 bridge.py 的 handle_request()，
保证 stdio-JSON / MCP 两种协议行为完全一致。
"""

import argparse
import json
import os
import sys

# 复用核心桥接层
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from bridge import handle_request, DEFAULT_CONNECTION  # noqa: E402

try:
    from mcp.server.fastmcp import FastMCP
except ImportError:
    print("ERROR: mcp package not installed. Run: pip install mcp", file=sys.stderr)
    sys.exit(1)


mcp = FastMCP("drone-debug")


def _call(request: dict) -> str:
    """统一走 bridge.handle_request，返回 JSON 字符串。"""
    return json.dumps(handle_request(request), ensure_ascii=False, default=str)


# ---------------------------------------------------------------------------
# 只读工具（遥测/诊断）
# ---------------------------------------------------------------------------

@mcp.tool()
def get_info(connect: str = DEFAULT_CONNECTION) -> str:
    """连接无人机并获取概要信息：飞控类型（ArduPilot/PX4）、解锁状态、
    飞行模式、电池、GPS 状态。开始任何无人机会话时应先调用本工具。"""
    return _call({"action": "get_info", "connect": connect})


@mcp.tool()
def telemetry(connect: str = DEFAULT_CONNECTION) -> str:
    """读取完整遥测：位置（经纬度/高度）、姿态（roll/pitch/yaw）、
    速度、电池、GPS 详情、VFR HUD。用于调试和状态监控。"""
    return _call({"action": "telemetry", "connect": connect})


@mcp.tool()
def preflight(connect: str = DEFAULT_CONNECTION) -> str:
    """执行起飞前安全检查：GPS 3D 锁定、卫星数、HDOP、电量、传感器健康。
    返回 {ok, issues}。任何解锁/起飞操作前必须先通过本检查。"""
    return _call({"action": "preflight", "connect": connect})


@mcp.tool()
def get_mode(connect: str = DEFAULT_CONNECTION) -> str:
    """读取当前飞行模式和基础模式标志（armed/guided/manual/stabilize）。"""
    return _call({"action": "get_mode", "connect": connect})


@mcp.tool()
def read_param(name: str, connect: str = DEFAULT_CONNECTION) -> str:
    """按名称读取单个飞控参数。示例：'WPNAV_SPEED'、'EKF2_AID_MASK'、'ARMING_CHECK'。"""
    return _call({"action": "read_param", "name": name, "connect": connect})


@mcp.tool()
def list_params(filter: str = "", connect: str = DEFAULT_CONNECTION) -> str:
    """列出飞控参数，可按子串过滤（如 'EKF2'、'WPNAV'、'ATC'）。用于参数探索。"""
    return _call({"action": "list_params", "filter": filter, "connect": connect})


# ---------------------------------------------------------------------------
# 危险工具（需确认，confirm 参数由上层 Agent/用户确认后传 true）
# ---------------------------------------------------------------------------

@mcp.tool()
def arm(connect: str = DEFAULT_CONNECTION, confirm: bool = False, force: bool = False) -> str:
    """危险操作：解锁电机。必须先通过 preflight 检查并取得用户确认
    （confirm=true）后调用。若有检查项失败，需用户明确同意才能 force=true。"""
    return _call({"action": "arm", "connect": connect,
                  "confirm": confirm, "force": force})


@mcp.tool()
def disarm(connect: str = DEFAULT_CONNECTION) -> str:
    """安全操作：立即上锁电机（无需确认，应急使用）。"""
    return _call({"action": "disarm", "connect": connect})


@mcp.tool()
def takeoff(alt_m: float = 10, connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：起飞到指定高度（米）。需要用户确认（confirm=true）。
    preflight 必须通过；未解锁时会先解锁。"""
    return _call({"action": "takeoff", "alt_m": alt_m,
                  "connect": connect, "confirm": confirm})


@mcp.tool()
def land(connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：原地降落。需要用户确认（confirm=true）。"""
    return _call({"action": "land", "connect": connect, "confirm": confirm})


@mcp.tool()
def rtl(connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：返航（RTL）回到 Home 点。需要用户确认（confirm=true）。"""
    return _call({"action": "rtl", "connect": connect, "confirm": confirm})


@mcp.tool()
def goto(lat: float, lon: float, alt_m: float = 50,
         connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：定点飞行到目标经纬度（相对高度）。需要用户确认（confirm=true）。
    无人机必须已解锁并处于 GUIDED（ArduPilot）或 OFFBOARD（PX4）模式。"""
    return _call({"action": "goto", "lat": lat, "lon": lon, "alt_m": alt_m,
                  "connect": connect, "confirm": confirm})


@mcp.tool()
def set_mode(mode: str, connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：切换飞行模式（GUIDED/LOITER/AUTO/RTL/STABILIZE...）。
    需要用户确认（confirm=true）。可用模式取决于飞控固件。"""
    return _call({"action": "set_mode", "mode": mode,
                  "connect": connect, "confirm": confirm})


@mcp.tool()
def write_param(name: str, value: float,
                connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：写入飞控参数，立即生效（部分参数需重启）。
    需要用户确认（confirm=true）。写入前应先 read_param 读出当前值。"""
    return _call({"action": "write_param", "name": name, "value": value,
                  "connect": connect, "confirm": confirm})


@mcp.tool()
def raw_command(command: str, params_json: str = "{}",
                connect: str = DEFAULT_CONNECTION, confirm: bool = False) -> str:
    """危险操作：发送原始 MAVLink COMMAND_LONG（高级调试用）。
    command 为 MAV_CMD 名称（如 'MAV_CMD_DO_CHANGE_SPEED'）或数字码。
    params_json 为 {"p1":0,...,"p7":0} 的 JSON 字符串。需要用户确认。"""
    try:
        params = json.loads(params_json) if params_json else {}
    except json.JSONDecodeError as e:
        return json.dumps({"ok": False, "error": f"params_json 无效: {e}"})
    return _call({"action": "raw_command", "command": command,
                  "params": params, "connect": connect, "confirm": confirm})


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description="无人机调试 MCP 服务器")
    parser.add_argument("--port", type=int, default=None,
                        help="HTTP 端口（省略则使用 stdio 模式）")
    parser.add_argument("--host", default="127.0.0.1",
                        help="HTTP 模式监听地址（默认 127.0.0.1）")
    args = parser.parse_args()

    if args.port:
        mcp.settings.host = args.host
        mcp.settings.port = args.port
        print(f"Drone MCP server (HTTP) on http://{args.host}:{args.port}/mcp",
              file=sys.stderr)
        mcp.run(transport="streamable-http")
    else:
        mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
