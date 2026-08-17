#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
无人机通用 Agent 桥接层（框架无关）
=====================================

任何能执行命令的 Agent 框架都可以通过 JSON stdio 协议调用：

    echo '{"action": "get_info"}' | python bridge.py
    echo '{"action": "telemetry"}' | python bridge.py
    echo '{"action": "arm", "confirm": true}' | python bridge.py

或者通过参数传递（便于不支持管道的调用方）：

    python bridge.py --request '{"action": "telemetry"}'

协议约定：
  - 请求：单行 JSON 对象从 stdin 读入（或 --request 参数）
  - 响应：单行 JSON 对象输出到 stdout（保证单行，方便解析）
  - 错误：{"ok": false, "error": "...", "code": "..."}
  - 危险动作（arm/takeoff/land/rtl/goto/write_param/set_mode）
    必须携带 "confirm": true，否则拒绝执行

依赖：pip install pymavlink
"""

import argparse
import json
import math
import sys
import time

try:
    from pymavlink import mavutil
except ImportError:
    print(json.dumps({
        "ok": False,
        "code": "MISSING_DEPENDENCY",
        "error": "pymavlink not installed. Run: pip install pymavlink",
    }))
    sys.exit(1)

# ---------------------------------------------------------------------------
# 常量
# ---------------------------------------------------------------------------

DEFAULT_CONNECTION = "udp:127.0.0.1:14550"
HEARTBEAT_TIMEOUT = 10  # 秒

# 需要显式确认的危险动作
DANGEROUS_ACTIONS = {
    "arm", "takeoff", "land", "rtl", "goto",
    "write_param", "set_mode", "raw_command", "set_position_target",
}

# 全部支持的动作（用于连接前校验，避免未知动作白等心跳超时）
SUPPORTED_ACTIONS = {
    "get_info", "telemetry", "preflight",
    "arm", "disarm", "takeoff", "land", "rtl", "goto",
    "get_mode", "set_mode",
    "read_param", "write_param", "list_params",
    "raw_command",
}

# 飞控类型代码 → 名称
AUTOPILOT_NAMES = {
    0: "Generic", 3: "PX4", 12: "ArduPilot",
}


# ---------------------------------------------------------------------------
# 连接管理
# ---------------------------------------------------------------------------

class DroneConnection:
    """单次调用内复用的连接封装。"""

    def __init__(self, connection_string):
        self.conn_str = connection_string
        try:
            self.mav = mavutil.mavlink_connection(connection_string)
        except Exception as e:
            raise RuntimeError(f"无法建立连接 {connection_string}: {e}")

        hb = self.mav.wait_heartbeat(timeout=HEARTBEAT_TIMEOUT)
        if hb is None:
            raise RuntimeError(
                f"连接 {connection_string} 后 {HEARTBEAT_TIMEOUT}s 内未收到心跳")

        self.target_system = self.mav.target_system
        self.target_component = self.mav.target_component
        self.hb = hb

    # ---------------- 读遥测 ----------------

    def heartbeat_info(self):
        hb = self.hb
        flags = mavutil.mavlink.MAV_MODE_FLAG
        return {
            "system_id": hb.get_srcSystem(),
            "component_id": hb.get_srcComponent(),
            "autopilot": AUTOPILOT_NAMES.get(hb.autopilot, f"unknown({hb.autopilot})"),
            "autopilot_code": hb.autopilot,
            "type": hb.type,
            "armed": bool(hb.base_mode & flags.SAFETY_ARMED),
            "guided": bool(hb.base_mode & flags.GUIDED_ENABLED),
            "base_mode": hb.base_mode,
            "custom_mode": hb.custom_mode,
        }

    def get_info(self):
        info = self.heartbeat_info()
        # 附加常用遥测
        self.mav.wait_for_message("SYS_STATUS", timeout=3)
        self.mav.wait_for_message("GPS_RAW_INT", timeout=3)
        battery = self.messages_summary_battery()
        gps = self.messages_summary_gps()
        if battery:
            info["battery"] = battery
        if gps:
            info["gps"] = gps
        return info

    def messages_summary_battery(self):
        st = self.mav.messages.get("SYS_STATUS")
        if not st:
            return None
        return {
            "remaining_pct": st.battery_remaining if st.battery_remaining >= 0 else None,
            "voltage_v": st.voltage_battery / 1000.0 if st.voltage_battery != 0xFFFF else None,
            "current_a": st.current_battery / 100.0 if st.current_battery != -1 else None,
        }

    def messages_summary_gps(self):
        g = self.mav.messages.get("GPS_RAW_INT")
        if not g:
            return None
        fix_names = {0: "no_gps", 1: "dead_reckoning", 2: "fix_2d",
                     3: "fix_3d", 4: "fix_3d_plus", 5: "time_only"}
        return {
            "fix_type": fix_names.get(g.fix_type, f"unknown({g.fix_type})"),
            "fix_type_code": g.fix_type,
            "satellites": g.satellites_visible,
            "hdop": g.eph / 100.0 if g.eph != 0xFFFF else None,
            "lat": g.lat / 1e7,
            "lon": g.lon / 1e7,
            "alt_m": g.alt / 1000.0,
        }

    def telemetry(self):
        # 主动请求几条常用消息
        for t in ("SYS_STATUS", "GPS_RAW_INT", "GLOBAL_POSITION_INT",
                  "ATTITUDE", "VFR_HUD"):
            self.mav.wait_for_message(t, timeout=3)

        out = {}

        pos = self.mav.messages.get("GLOBAL_POSITION_INT")
        if pos:
            out["position"] = {
                "lat": pos.lat / 1e7,
                "lon": pos.lon / 1e7,
                "alt_msl_m": pos.alt / 1000.0,
                "alt_rel_m": pos.relative_alt / 1000.0,
                "vx_ms": pos.vx / 100.0,
                "vy_ms": pos.vy / 100.0,
                "vz_ms": pos.vz / 100.0,
                "heading_deg": pos.hdg / 100.0,
            }

        att = self.mav.messages.get("ATTITUDE")
        if att:
            out["attitude"] = {
                "roll_deg": math.degrees(att.roll),
                "pitch_deg": math.degrees(att.pitch),
                "yaw_deg": math.degrees(att.yaw),
                "rollspeed_dps": math.degrees(att.rollspeed),
                "pitchspeed_dps": math.degrees(att.pitchspeed),
                "yawspeed_dps": math.degrees(att.yawspeed),
            }

        battery = self.messages_summary_battery()
        if battery:
            out["battery"] = battery

        gps = self.messages_summary_gps()
        if gps:
            out["gps"] = gps

        hud = self.mav.messages.get("VFR_HUD")
        if hud:
            out["vfr"] = {
                "airspeed_ms": hud.airspeed,
                "groundspeed_ms": hud.groundspeed,
                "heading_deg": hud.heading,
                "throttle_pct": hud.throttle,
                "climb_ms": hud.climb,
            }

        out["heartbeat"] = self.heartbeat_info()
        return out

    # ---------------- 飞行前检查 ----------------

    def preflight(self):
        """起飞前安全检查，返回 {ok, issues[]}。"""
        issues = []

        self.mav.wait_for_message("GPS_RAW_INT", timeout=5)
        self.mav.wait_for_message("SYS_STATUS", timeout=5)

        gps = self.mav.messages.get("GPS_RAW_INT")
        if not gps:
            issues.append("无法获取 GPS 状态")
        elif gps.fix_type < 3:
            issues.append(f"GPS 未锁定 3D（当前 fix_type={gps.fix_type}）")
        elif gps.satellites_visible < 6:
            issues.append(f"卫星数量不足（当前 {gps.satellites_visible}，建议 >= 6）")
        elif gps.eph != 0xFFFF and gps.eph / 100.0 > 2.0:
            issues.append(f"GPS HDOP 过大（{gps.eph / 100.0:.2f}，建议 < 2.0）")

        batt = self.mav.messages.get("SYS_STATUS")
        if batt:
            if 0 <= batt.battery_remaining < 15:
                issues.append(f"电量过低（{batt.battery_remaining}%，需 >= 15%）")
            if batt.voltage_battery != 0xFFFF and batt.voltage_battery / 1000.0 < 10.5:
                issues.append(f"电压过低（{batt.voltage_battery / 1000.0:.2f}V）")

        if self.heartbeat_info()["armed"]:
            issues.append("无人机已解锁（armed），请先确认状态")

        st = self.mav.messages.get("SYS_STATUS")
        if st:
            # onbaord sensors: present&enabled 但不健康 → 异常
            pe = st.onboard_control_sensors_present & st.onboard_control_sensors_enabled
            if pe & ~st.onboard_control_sensors_health:
                issues.append("机载传感器健康检查异常（HEALTH 位缺失）")

        return {"ok": len(issues) == 0, "issues": issues}

    # ---------------- 指令执行 ----------------

    def _wait_ack(self, timeout=8):
        """等待 COMMAND_ACK，返回 (accepted, result_name)。"""
        start = time.time()
        while time.time() - start < timeout:
            msg = self.mav.recv_match(type="COMMAND_ACK", blocking=True, timeout=1)
            if msg is None:
                continue
            accepted = msg.result == mavutil.mavlink.MAV_RESULT_ACCEPTED
            names = {0: "ACCEPTED", 1: "TEMPORARILY_REJECTED", 2: "DENIED",
                     3: "UNSUPPORTED", 4: "FAILED", 5: "IN_PROGRESS",
                     6: "CANCELLED"}
            return accepted, names.get(msg.result, f"RESULT_{msg.result}")
        return False, "TIMEOUT"

    def _send_cmd_long(self, cmd, p1=0, p2=0, p3=0, p4=0, p5=0, p6=0, p7=0):
        self.mav.mav.command_long_send(
            self.target_system, self.target_component, cmd,
            0, p1, p2, p3, p4, p5, p6, p7)
        return self._wait_ack()

    def arm(self, force=False):
        # 21196 = 跳过安全检查的 magic，正常情况不用
        p1 = 0 if force else 21196
        ok, res = self._send_cmd_long(
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, p1)
        return {"accepted": ok, "result": res, "action": "arm"}

    def disarm(self):
        ok, res = self._send_cmd_long(
            mavutil.mavlink.MAV_CMD_COMPONENT_ARM_DISARM, 0)
        return {"accepted": ok, "result": res, "action": "disarm"}

    def takeoff(self, alt_m):
        ok, res = self._send_cmd_long(
            mavutil.mavlink.MAV_CMD_NAV_TAKEOFF, 0, 0, 0, 0, 0, 0, alt_m)
        return {"accepted": ok, "result": res, "action": "takeoff",
                "altitude_m": alt_m}

    def land(self):
        ok, res = self._send_cmd_long(mavutil.mavlink.MAV_CMD_NAV_LAND)
        return {"accepted": ok, "result": res, "action": "land"}

    def rtl(self):
        ok, res = self._send_cmd_long(
            mavutil.mavlink.MAV_CMD_NAV_RETURN_TO_LAUNCH)
        return {"accepted": ok, "result": res, "action": "rtl"}

    def goto(self, lat, lon, alt_m):
        """飞往目标点（相对高度坐标系）。"""
        frame = mavutil.mavlink.MAV_FRAME_GLOBAL_RELATIVE_ALT_INT
        # 类型掩码：仅使用位置
        type_mask = 0b0000111111111000
        self.mav.mav.set_position_target_global_int_send(
            0, self.target_system, self.target_component,
            frame, type_mask,
            int(lat * 1e7), int(lon * 1e7), alt_m,
            0, 0, 0, 0, 0, 0, 0, 0)
        return {"accepted": True, "result": "SENT",
                "action": "goto", "lat": lat, "lon": lon, "alt_m": alt_m}

    def get_mode(self):
        return self.heartbeat_info()

    def set_mode(self, mode_name):
        """设置飞行模式（GUIDED / LOITER / AUTO / RTL ...）。"""
        mode_name = mode_name.upper()
        mapping = mavutil.mode_mapping_byname(self.mav.get_capabilities())
        if mapping is None or mode_name not in mapping:
            available = sorted(mapping.keys()) if mapping else []
            return {"accepted": False, "error": f"未知模式 {mode_name}",
                    "available_modes": available}
        mode_id = mapping[mode_name]
        self.mav.mav.set_mode_send(
            self.target_system,
            mavutil.mavlink.MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
            mode_id)
        time.sleep(1)
        # 重新收心跳验证
        hb = self.mav.wait_heartbeat(timeout=5)
        current = hb.custom_mode if hb else None
        return {"accepted": current == mode_id, "action": "set_mode",
                "mode": mode_name, "custom_mode": current}

    # ---------------- 参数 ----------------

    def read_param(self, name):
        self.mav.mav.param_request_read_send(
            self.target_system, self.target_component, name.encode(), -1)
        for _ in range(50):
            msg = self.mav.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.2)
            if msg and msg.param_id.decode(errors="ignore").rstrip("\x00") == name:
                return {"name": name, "value": msg.param_value}
        return None

    def write_param(self, name, value):
        self.mav.mav.param_set_send(
            self.target_system, self.target_component,
            name.encode(), float(value),
            mavutil.mavlink.MAV_PARAM_TYPE_REAL32)
        for _ in range(50):
            msg = self.mav.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.2)
            if msg and msg.param_id.decode(errors="ignore").rstrip("\x00") == name:
                return {"name": name, "value": msg.param_value,
                        "requested": float(value),
                        "confirmed": abs(msg.param_value - float(value)) < 1e-4}
        return {"name": name, "requested": float(value), "confirmed": False,
                "error": "未收到飞控确认"}

    def list_params(self, filter_str="", timeout=20):
        self.mav.mav.param_request_list_send(
            self.target_system, self.target_component)
        params = {}
        start = time.time()
        while time.time() - start < timeout:
            msg = self.mav.recv_match(type="PARAM_VALUE", blocking=True, timeout=0.5)
            if msg is None:
                # 连续 0.5s 无新参数视为传输完成
                if params:
                    break
                continue
            pid = msg.param_id.decode(errors="ignore").rstrip("\x00")
            params[pid] = msg.param_value
        if filter_str:
            flt = filter_str.upper()
            params = {k: v for k, v in params.items() if flt in k.upper()}
        return {"count": len(params), "params": params}

    # ---------------- 原始指令 ----------------

    def raw_command(self, command, params):
        """发送任意 COMMAND_LONG。command 为 MAV_CMD 名称或数字。"""
        # 支持名称查找，例如 "MAV_CMD_NAV_TAKEOFF" 或纯数字
        cmd = command
        if isinstance(command, str):
            attr = getattr(mavutil.mavlink, command, None)
            if attr is None and command.isdigit():
                attr = int(command)
            if attr is None:
                return {"accepted": False,
                        "error": f"未知命令 {command}"}
            cmd = attr
        ps = [float(params.get(f"p{i}", 0)) for i in range(1, 8)]
        ok, res = self._send_cmd_long(cmd, *ps)
        return {"accepted": ok, "result": res, "command": str(command)}


# ---------------------------------------------------------------------------
# 动作分发
# ---------------------------------------------------------------------------

def handle_request(req: dict) -> dict:
    """处理一个 JSON 请求，返回 JSON 可序列化的 dict。"""
    action = req.get("action")
    if not action:
        return {"ok": False, "code": "BAD_REQUEST", "error": "缺少 action 字段"}

    # 连接前校验动作名（未知动作不应白等心跳超时）
    if action not in SUPPORTED_ACTIONS:
        return {"ok": False, "code": "UNKNOWN_ACTION",
                "error": f"未知动作 '{action}'",
                "available_actions": sorted(SUPPORTED_ACTIONS)}

    # 安全闸门：危险动作必须显式确认
    if action in DANGEROUS_ACTIONS and not req.get("confirm"):
        return {
            "ok": False,
            "code": "NEEDS_CONFIRMATION",
            "error": f"动作 '{action}' 属于危险操作，请求需包含 \"confirm\": true",
        }

    conn_str = req.get("connect", DEFAULT_CONNECTION)
    drone = DroneConnection(conn_str)

    if action == "get_info":
        return {"ok": True, "data": drone.get_info()}

    if action == "telemetry":
        return {"ok": True, "data": drone.telemetry()}

    if action == "preflight":
        return {"ok": True, "data": drone.preflight()}

    if action == "arm":
        return {"ok": True, "data": drone.arm(force=req.get("force", False))}

    if action == "disarm":
        return {"ok": True, "data": drone.disarm()}

    if action == "takeoff":
        alt = float(req.get("alt_m", 10))
        return {"ok": True, "data": drone.takeoff(alt)}

    if action == "land":
        return {"ok": True, "data": drone.land()}

    if action == "rtl":
        return {"ok": True, "data": drone.rtl()}

    if action == "goto":
        try:
            lat = float(req["lat"])
            lon = float(req["lon"])
        except (KeyError, ValueError):
            return {"ok": False, "code": "BAD_REQUEST",
                    "error": "goto 需要 lat/lon 数值字段"}
        alt = float(req.get("alt_m", 50))
        return {"ok": True, "data": drone.goto(lat, lon, alt)}

    if action == "get_mode":
        return {"ok": True, "data": drone.get_mode()}

    if action == "set_mode":
        mode = req.get("mode", "")
        if not mode:
            return {"ok": False, "code": "BAD_REQUEST", "error": "set_mode 需要 mode 字段"}
        return {"ok": True, "data": drone.set_mode(mode)}

    if action == "read_param":
        name = req.get("name", "")
        if not name:
            return {"ok": False, "code": "BAD_REQUEST", "error": "read_param 需要 name 字段"}
        result = drone.read_param(name)
        if result is None:
            return {"ok": False, "code": "PARAM_NOT_FOUND", "error": f"参数 {name} 不存在"}
        return {"ok": True, "data": result}

    if action == "write_param":
        name = req.get("name", "")
        if not name or "value" not in req:
            return {"ok": False, "code": "BAD_REQUEST",
                    "error": "write_param 需要 name 和 value 字段"}
        return {"ok": True, "data": drone.write_param(name, req["value"])}

    if action == "list_params":
        return {"ok": True, "data": drone.list_params(req.get("filter", ""))}

    if action == "raw_command":
        if "command" not in req:
            return {"ok": False, "code": "BAD_REQUEST", "error": "raw_command 需要 command 字段"}
        return {"ok": True, "data": drone.raw_command(req["command"], req.get("params", {}))}

    # 理论上不可达：action 已在连接前校验过
    return {"ok": False, "code": "UNKNOWN_ACTION", "error": f"未知动作 '{action}'"}


# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------

def read_stdin_robust() -> str:
    """读取 stdin 并容忍编码差异（UTF-8 BOM / UTF-16 / GBK）。

    Windows PowerShell 5 的管道默认带 BOM 或使用 UTF-16，
    直接 sys.stdin.read() 会把 BOM 混进 JSON 导致解析失败。
    """
    data = sys.stdin.buffer.read()
    if not data:
        return ""
    for enc in ("utf-8-sig", "utf-8", "utf-16", "gbk"):
        try:
            text = data.decode(enc)
        except (UnicodeDecodeError, UnicodeError):
            continue
        # UTF-16 误用其他编码解出的文本会带大量 \x00
        if "\x00" in text:
            continue
        return text.strip()
    # 全部失败时做最后兜底
    return data.decode("utf-8", errors="replace").strip().lstrip("\ufeff")


def main():
    parser = argparse.ArgumentParser(description="无人机通用 Agent 桥接层")
    parser.add_argument("--request", help="JSON 请求字符串（默认从 stdin 读取）")
    parser.add_argument("--connect", default=None,
                        help="默认连接串（可被请求 JSON 内 connect 字段覆盖）")
    args = parser.parse_args()

    # 读取请求
    if args.request:
        raw = args.request.strip().lstrip("\ufeff")
    else:
        raw = read_stdin_robust()

    if not raw:
        print(json.dumps({
            "ok": False, "code": "EMPTY_REQUEST",
            "error": "请求为空。用法: echo '{\"action\":\"get_info\"}' | python bridge.py",
        }))
        sys.exit(1)

    try:
        req = json.loads(raw)
    except json.JSONDecodeError as e:
        print(json.dumps({
            "ok": False, "code": "INVALID_JSON", "error": f"JSON 解析失败: {e}",
        }))
        sys.exit(1)

    if args.connect and "connect" not in req:
        req["connect"] = args.connect

    try:
        resp = handle_request(req)
    except RuntimeError as e:
        resp = {"ok": False, "code": "CONNECTION_ERROR", "error": str(e)}
    except Exception as e:  # 兜底，保证永远输出合法 JSON
        resp = {"ok": False, "code": "INTERNAL_ERROR", "error": f"{type(e).__name__}: {e}"}

    # 单行 JSON 输出（ensure_ascii=False 保留中文可读性）
    print(json.dumps(resp, ensure_ascii=False, default=str))


if __name__ == "__main__":
    main()
