# Drone Agent Tools

面向现有 LLM Agent 的无人机安全诊断与调参工具服务。第一版只覆盖：

- 飞行前检查
- 参数读取、搜索、导出与保守诊断
- DataFlash、TLog、ULog 离线日志分析
- 可审计、可验证、可回滚的参数变更集

项目**不提供**解锁、起飞、降落、返航、航点飞行或原始 MAVLink 控制工具。

## 安全边界

只有 `apply_parameter_changes` 和 `rollback_parameter_changes` 会修改飞控参数。写入流程由服务端强制执行：

```text
prepare changes
      │ 读取并保存原值
      ▼
返回 change_set_id + 精确确认短语
      │
      ▼
apply changes
      ├─ 拒绝已解锁飞行器
      ├─ 校验飞行器身份
      ├─ 校验参数原值没有漂移
      ├─ 保存快照
      ├─ 逐项写入和回读
      └─ 任一项失败则自动回滚已写项目
```

变更集默认 30 分钟过期，持久化在 `~/.drone-agent/change-sets/`。参数备份和导出分别保存在：

- `~/.drone-agent/snapshots/`
- `~/.drone-agent/parameter-exports/`

可通过环境变量 `DRONE_AGENT_DATA_DIR` 修改数据目录。

## Codex 一键安装（Windows）

本仓库已经打包为 repo Marketplace 中的 Codex Plugin。PR 合并前可以直接安装当前发布分支：

```powershell
codex plugin marketplace add Xyxiaoyan/drone-agent-tools --ref agent/safe-diagnostics-v1
```

合并到 `main` 后使用稳定安装命令：

```powershell
codex plugin marketplace add Xyxiaoyan/drone-agent-tools
```

重启 Codex 后，`Drone Agent Tools` 会按 Marketplace 策略自动安装并启用。也可以在 Codex 的 Plugins Directory 中找到它并点击安装。

插件自带诊断 Skill 与 MCP 服务。第一次使用会在 `%LOCALAPPDATA%\DroneAgentTools\runtime-v2` 创建隔离 Python 环境并安装运行依赖；此后直接复用。Codex 自带的 Python 会被自动检测，也可以通过 `DRONE_AGENT_PYTHON` 指向 Python 3.10+。首次使用需要访问 Python 包索引。

插件的参数变更记录、快照和导出保存在 `%LOCALAPPDATA%\DroneAgentTools\state`。只有参数应用与回滚工具要求 Codex 运行时批准，并且服务端仍会再次要求精确确认短语。

当前的一键启动器针对 Windows Codex Desktop/QGC 工作流。macOS 与 Linux 可继续使用下面的 Python/MCP 安装方式。

## Python 包安装

```bash
pip install -e .
```

按使用方式安装可选依赖：

```bash
pip install -e ".[mcp]"         # MCP 服务
pip install -e ".[ulog]"        # PX4 ULog
pip install -e ".[langchain]"   # LangChain 适配器
pip install -e ".[dev]"         # 测试和 lint
```

Python 3.10 及以上版本。DataFlash `.bin`、MAVLink `.tlog/.log` 和实时飞控连接使用 `pymavlink`；PX4 `.ulg` 需要 `pyulog`。

## MCP 接入

stdio 模式：

```json
{
  "mcpServers": {
    "drone-diagnostics": {
      "command": "python",
      "args": ["C:/path/to/drone-agent-tools/mcp_server.py"]
    }
  }
}
```

本机 HTTP 模式：

```bash
python mcp_server.py --host 127.0.0.1 --port 8800
```

HTTP 服务默认只应监听回环地址。当前版本没有远程身份认证，不应直接暴露到公网或不可信局域网。

## JSON bridge

单次调用：

```bash
echo '{"action":"get_context"}' | python bridge.py
echo '{"action":"preflight"}' | python bridge.py
echo '{"action":"search_params","query":"BATT"}' | python bridge.py
echo '{"action":"analyze_log","path":"flight.bin"}' | python bridge.py
```

持久会话模式使用一行一个 JSON 请求，可以复用 MAVLink 连接：

```bash
python bridge.py --serve
```

默认连接是 `udp:127.0.0.1:14550`，也可以在每个请求中传入：

```json
{"action":"get_context","connect":"serial:COM3:115200"}
```

## OpenAI Function Calling

`manifest.json` 是 OpenAI tools 格式：

```python
import json

from adapters.generic import call_tool, get_openai_tools

tools = get_openai_tools()
response = client.chat.completions.create(
    model="your-model",
    messages=messages,
    tools=tools,
)

for tool_call in response.choices[0].message.tool_calls:
    result = call_tool(
        tool_call.function.name,
        json.loads(tool_call.function.arguments),
    )
```

适配器在进程内维护持久 `ServiceRegistry`，不会为每个工具调用重新启动 bridge。

## 参数修改示例

第一步只准备变更，不写飞控：

```json
{
  "action": "prepare_param_changes",
  "changes": [
    {
      "name": "WPNAV_SPEED",
      "value": 400,
      "reason": "在狭小测试场地降低导航速度"
    }
  ]
}
```

返回结果包含类似：

```json
{
  "change_set_id": "chg_a1b2c3d4e5f6",
  "status": "prepared",
  "confirmation": "APPLY chg_a1b2c3d4e5f6"
}
```

用户检查旧值、新值、理由和风险后，才能把该短语原样传给执行工具：

```json
{
  "action": "apply_param_changes",
  "change_set_id": "chg_a1b2c3d4e5f6",
  "confirmation": "APPLY chg_a1b2c3d4e5f6"
}
```

成功后响应会返回 `ROLLBACK <change_set_id>` 短语。回滚也要求精确确认，并拒绝已解锁飞行器或已经发生参数漂移的情况。

## 工具列表

| Tool | 修改飞控 | 说明 |
|---|---:|---|
| `drone_get_context` | 否 | 飞控、模式、电池、GPS |
| `drone_run_preflight` | 否 | GPS、电池、传感器、安全参数检查 |
| `drone_read_parameter` | 否 | 精确读取参数 |
| `drone_search_parameters` | 否 | 按名称搜索参数 |
| `drone_export_parameters` | 否 | 保存完整参数快照 |
| `drone_diagnose_parameters` | 否 | 运行确定性的保守安全规则 |
| `drone_analyze_log` | 否 | 离线日志分析 |
| `drone_prepare_parameter_changes` | 否 | 生成持久变更集 |
| `drone_apply_parameter_changes` | **是** | 确认、快照、写入、回读、失败回滚 |
| `drone_verify_parameter_changes` | 否 | 再次回读验证 |
| `drone_rollback_parameter_changes` | **是** | 恢复变更前参数 |

## 日志分析原则

日志分析输出结构化指标、证据和可能原因，但不会直接生成或执行 PID/滤波器写入。机械振动、电机或桨叶问题应优先通过机械检查处理，不能用参数修改掩盖。

第一版指标包括：

- IMU 加速度 RMS、峰值和 clipping
- GPS 3D Fix、卫星数和 HDOP
- 电池最低电压和最低剩余电量
- 错误/事件记录数量

## 测试

不连接真机即可运行安全工作流测试：

```bash
python -m unittest discover -v
```

测试覆盖变更准备、精确确认、参数漂移拒绝、已解锁拒绝、写入失败自动回滚、显式回滚、飞前参数阻断和飞行控制工具不可用。

真机前必须先使用 ArduPilot/PX4 SITL 完成集成验证。当前仓库中的单元测试不能替代 SITL 和实机地面测试。

## 当前限制

- 第一版安全参数规则以 ArduPilot 常见安全项为主；未知固件不会猜测参数语义。
- PID、滤波器和 EKF 参数不会仅根据当前参数值自动推荐。
- `MAV_PARAM_TYPE_REAL32` 仍是初版写入路径；不同参数协议和类型需要继续扩展。
- HTTP 模式暂无鉴权，只适合可信本机环境。
- 飞前检查是诊断辅助，不能替代固件自身的 arming checks 和人工检查清单。

## License

MIT
