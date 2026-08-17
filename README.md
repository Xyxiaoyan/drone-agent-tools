# Drone Agent Tools

框架无关的无人机调试/控制工具集。一套核心逻辑（pymavlink），三种接入协议，适配任何 LLM Agent 框架。

## 目录结构

```
drone-agent-tools/
├── bridge.py                  # 核心：JSON stdio 桥接层（任何能跑命令的 Agent 都能用）
├── manifest.json              # 工具清单（OpenAI function calling 格式，通用标准）
├── mcp_server.py              # MCP 协议服务器（Claude/Cursor/Trae/Continue 原生支持）
└── adapters/
    ├── generic.py             # 通用适配器：manifest → 任意框架 + call_tool() 执行入口
    └── langchain_adapter.py   # LangChain @tool 生成示例
```

## 安装

```bash
pip install pymavlink          # bridge 必需
pip install mcp                # 仅 mcp_server.py 需要
```

## 三种接入方式

### 方式 1：JSON stdio（万能，零依赖框架）

任何能执行 shell 命令的 Agent（自研 Agent、Claude Code、Cursor、Trae、bash 脚本……）都能直接用：

```bash
# 请求：单行 JSON 进 stdin → 响应：单行 JSON 出 stdout
echo '{"action":"get_info"}' | python bridge.py
echo '{"action":"telemetry"}' | python bridge.py
echo '{"action":"preflight"}' | python bridge.py

# 危险动作必须显式确认
echo '{"action":"takeoff","alt_m":10,"confirm":true}' | python bridge.py
echo '{"action":"land","confirm":true}' | python bridge.py

# 参数
echo '{"action":"read_param","name":"WPNAV_SPEED"}' | python bridge.py
echo '{"action":"list_params","filter":"EKF2"}' | python bridge.py
echo '{"action":"goto","lat":39.9042,"lon":116.4074,"alt_m":50,"confirm":true}' | python bridge.py

# 指定连接方式（默认 udp:127.0.0.1:14550）
echo '{"action":"get_info","connect":"serial:COM3:115200"}' | python bridge.py
echo '{"action":"get_info","connect":"tcp:192.168.1.10:5760"}' | python bridge.py
```

响应格式（永远单行，方便任何语言解析）：

```json
{"ok": true, "data": {"autopilot": "ArduPilot", "armed": false, ...}}
{"ok": false, "code": "NEEDS_CONFIRMATION", "error": "..."}
```

### 方式 2：MCP 协议（推荐给 MCP 客户端）

Claude Desktop / Cursor / Trae / Cline / Continue 等 MCP 客户端直接挂载：

```json
{
  "mcpServers": {
    "drone": {
      "command": "python",
      "args": ["C:/path/to/drone-agent-tools/mcp_server.py"]
    }
  }
}
```

或远程 HTTP 模式：

```bash
python mcp_server.py --port 8800
# 客户端连 http://127.0.0.1:8800/mcp
```

### 方式 3：OpenAI function calling（自研 Agent 主力方式）

`manifest.json` 就是标准 OpenAI tools 格式，DeepSeek/通义/智谱/vLLM 等 OpenAI 兼容 API 全部可用：

```python
from adapters.generic import get_openai_tools, call_tool

tools = get_openai_tools()          # 直接塞进 chat.completions.create(tools=tools)
resp = client.chat.completions.create(
    model="deepseek-chat",
    messages=[...],
    tools=tools,
)
for tc in resp.choices[0].message.tool_calls:
    result = call_tool(tc.function.name, json.loads(tc.function.arguments))
    # result 已是 dict，含安全闸门校验
```

LangChain 一行接入：

```python
from adapters.langchain_adapter import build_drone_tools
tools = build_drone_tools()         # 直接给 create_react_agent() 用
```

## 全部动作一览

| action | 危险 | 说明 | 关键参数 |
|--------|------|------|---------|
| `get_info` | - | 连接概要：飞控类型/解锁状态/模式/电池/GPS | `connect` |
| `telemetry` | - | 完整遥测：位置/姿态/速度/电池/GPS/VFR | `connect` |
| `preflight` | - | 起飞前安全检查 → `{ok, issues[]}` | `connect` |
| `arm` | ⚠️ | 解锁电机 | `confirm`, `force` |
| `disarm` | - | 上锁（应急安全动作，无需确认） | - |
| `takeoff` | ⚠️ | 起飞到指定高度 | `alt_m`, `confirm` |
| `land` | ⚠️ | 原地降落 | `confirm` |
| `rtl` | ⚠️ | 返航 | `confirm` |
| `goto` | ⚠️ | 定点飞行（GUIDED/OFFBOARD 模式） | `lat`, `lon`, `alt_m`, `confirm` |
| `get_mode` | - | 读当前模式 | - |
| `set_mode` | ⚠️ | 切模式（GUIDED/LOITER/AUTO...） | `mode`, `confirm` |
| `read_param` | - | 读参数 | `name` |
| `write_param` | ⚠️ | 写参数 | `name`, `value`, `confirm` |
| `list_params` | - | 列参数（可过滤） | `filter` |
| `raw_command` | ⚠️ | 原始 MAVLink COMMAND_LONG | `command`, `params`, `confirm` |

## 安全模型（三层防线）

1. **bridge.py 内置闸门**：危险 action 不带 `"confirm": true` 直接拒绝（`NEEDS_CONFIRMATION`）
2. **adapters/generic.py 二次校验**：OpenAI function calling 路径独立复检 confirm
3. **preflight 前置检查**：arm/takeoff 前应先调 `preflight`，检查 GPS 3D 锁定、卫星数、HDOP、电量、传感器健康

建议在你的 Agent 系统提示词中加入：

```
- 任何 arm/takeoff/land/rtl/goto/set_mode/write_param 调用前，必须先向用户展示参数并获得明确同意，再传 confirm=true
- arm 或 takeoff 前必须先调用 preflight 且 issues 为空
```

## 连接串速查

| 场景 | 连接串 |
|------|--------|
| QGC/SITL 仿真 | `udp:127.0.0.1:14550` |
| USB 直连 | `serial:COM3:115200`（Windows）/ `serial:/dev/ttyUSB0:115200`（Linux） |
| WiFi 数传 | `tcp:192.168.1.10:5760` |

> 注意：与 QGroundControl 同时使用时，优先通过 QGC 的 UDP 转发端口（14550）连接，
> 避免与地面站抢占串口。

## 测试

无真机时用 SITL 仿真验证：

```bash
# 安装 ArduPilot SITL 后
sim_vehicle.py -v ArduCopter --map --console
# 另一终端
echo '{"action":"get_info"}' | python bridge.py
```

快速自检（不连无人机，验证协议层）：

```bash
echo '' | python bridge.py                       # 空请求 → EMPTY_REQUEST
echo 'not json' | python bridge.py               # 坏 JSON → INVALID_JSON
echo '{"action":"takeoff"}' | python bridge.py   # 未确认 → NEEDS_CONFIRMATION
echo '{"action":"xxx"}' | python bridge.py       # 未知动作 → UNKNOWN_ACTION + 可用列表
python adapters/generic.py                       # 适配器演示（会尝试连无人机）
```
