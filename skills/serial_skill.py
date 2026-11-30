"""
Skill 4：指示灯串口通道（最小 Demo）

本模块不再直接暴露给 LLM —— 动作已并入 test_skill 的 run_test：
Agent 只能执行名为 motor_start / motor_stop 的"内置动作"，再由本模块下发字节。

协议（对应 STM32 demo 的状态机，115200 8N1，一次一个字节）：

    0x01  →  灯亮，MCU 应答 "ON"
    0x02  →  灯灭，MCU 应答 "OFF"

上位机必须读到应答正文才算动作生效；只有写出、没有回读，就是"发了但不知道成没成"。
安全边界：字节值只存在于 config.MOTOR_CMD，LLM 既碰不到字节，也拼不出新动作名。
"""
from __future__ import annotations

import json
from datetime import datetime

from langchain.tools import tool

from config import (LED_STATE_FILE, MOTOR_CMD, SERIAL_BAUD, SERIAL_PORT,
                    SERIAL_TX_LOG, SERIAL_TIMEOUT)
from skill_base import log


# ============ 底层：发 1 个字节 ============
def _import_serial():
    try:
        import serial  # type: ignore
        return serial
    except ImportError:
        return None


def _list_serial_ports() -> list:
    """单独抽出来：pyserial 的 list_ports 必须显式 import serial.tools"""
    from serial.tools import list_ports  # type: ignore
    return list(list_ports.comports())


def _write_tx_log(byte_val: int, action: str, mode: str, note: str = "") -> None:
    """把每次发送记录到 sandbox/serial_tx.log（模拟模式也记，方便查）"""
    try:
        SERIAL_TX_LOG.parent.mkdir(parents=True, exist_ok=True)
        with open(SERIAL_TX_LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S} [{mode}] "
                    f"{action} 0x{byte_val:02X}({byte_val})"
                    f"{'  # ' + note if note else ''}\n")
    except Exception as e:
        log.warning(f"写串口日志失败：{e}")


def current_port() -> str:
    """已确认的串口优先（sandbox\test_port.json），其次环境变量/配置；都没有返回空串"""
    try:
        from config import TEST_PORT_STATE
        import json as _json
        p = _json.loads(TEST_PORT_STATE.read_text(encoding="utf-8")).get("port") or ""
        if p:
            return str(p)
    except Exception:
        pass
    return SERIAL_PORT or ""


def _write_led_state(state: str, reply: str, mode: str) -> None:
    """每次动作生效后落盘当前灯状态，方便"上一拍到底是什么状态"可查"""
    try:
        LED_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LED_STATE_FILE.write_text(json.dumps({
            "state": state,
            "reply": reply,
            "mode": mode,
            "at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        }, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:
        log.warning(f"写灯状态失败：{e}")


def _read_reply(port, tries: int = 3) -> str:
    """
    读下位机应答（一行）。最多读 tries 行，跳过上电时残留的 "READY"
    这种无关行；读到第一条非空行就返回，读不到返回空串。
    """
    for _ in range(tries):
        try:
            raw = port.readline()
        except Exception:
            return ""
        if not raw:
            continue
        line = raw.decode("ascii", errors="replace").strip()
        if line and line.upper() != "READY":
            return line
    return ""


def _send_byte(action: str) -> tuple[bool, str]:
    """
    统一出口：校验动作名 → 取字节 → 真发 → 回读应答 → 判生效。
    motor_start / motor_stop 都走这里，只有 action 不同。
    返回 (是否生效, 给上层的文本)
    """
    if action not in MOTOR_CMD:
        return False, f"[协议错误] 未定义的动作 '{action}'，可用：{'、'.join(MOTOR_CMD.keys())}"

    byte_val = MOTOR_CMD[action]["byte"]
    desc = MOTOR_CMD[action]["desc"]
    expect = MOTOR_CMD[action]["expect"]
    log.info(f"[Skill] 指示灯 {action}({desc}) -> 0x{byte_val:02X}，期望应答 {expect}")

    port_name = current_port()

    # ① 没有可用端口 → 模拟发送（不碰硬件）
    if not port_name:
        _write_tx_log(byte_val, action, "DRY-RUN", "没有已确认的串口")
        return False, (f"[模拟发送] 没有已确认的串口（先用 set_test_port 绑定）\n"
                       f"动作: {desc}\n"
                       f"发送字节: 0x{byte_val:02X} ({byte_val})\n"
                       f"已写入: {SERIAL_TX_LOG.name}\n"
                       f"接上板子后先用 set_test_port 确认串口，即可真实下发并读回应答")

    serial_mod = _import_serial()
    if serial_mod is None:
        _write_tx_log(byte_val, action, "FALLBACK", "pyserial 未安装")
        return False, "[环境错误] 未安装 pyserial，请执行：py -m pip install pyserial"

    # ② 真发 + 回读：只写出不回读，就等于"发了但不知道成没成"
    try:
        with serial_mod.Serial(port=port_name, baudrate=SERIAL_BAUD,
                               timeout=SERIAL_TIMEOUT, write_timeout=SERIAL_TIMEOUT) as port:
            try:
                port.reset_input_buffer()      # 丢掉打开瞬间的残留字节（如 READY）
            except Exception:
                pass
            port.write(bytes([byte_val]))
            port.flush()
            reply = _read_reply(port)
    except Exception as e:
        _write_tx_log(byte_val, action, "FAILED", f"{type(e).__name__}: {e}")
        log.warning(f"[串口失败] {port_name}: {e}")
        return False, (f"[串口异常] {port_name} 打开/发送失败：{e}\n"
                       f"排查：① 口是否被串口助手占用 ② 波特率是否 {SERIAL_BAUD} ③ 是否装 CH340 驱动")

    # ③ 有应答且与期望一致 → 动作真正生效
    if reply and reply.upper().startswith(expect):
        _write_tx_log(byte_val, action, "OK", f"应答 {reply}")
        if expect == "STATE:":
            # 查询类：状态以下位机回的最新的为准
            st = "ON" if reply.upper().endswith("ON") else "OFF"
            _write_led_state(st, reply, "真实串口")
            return True, (f"[已生效] {port_name}@{SERIAL_BAUD} 查询 0x00，"
                          f"板子应答：{reply}\n"
                          f"灯当前状态：{'亮' if st == 'ON' else '灭'}")
        _write_led_state("ON" if expect == "ON" else "OFF", reply, "真实串口")
        log.info(f"[串口] {port_name} <- 0x{byte_val:02X}，应答 {reply}")
        return True, (f"[已生效] {port_name}@{SERIAL_BAUD} 下发 0x{byte_val:02X}（{desc}），"
                      f"板子应答：{reply}\n"
                      f"灯状态：{'亮' if expect == 'ON' else '灭'}")

    # ④ 无声或应答不符 → 明确报告失败，不给"应该成功了"的余地
    _write_tx_log(byte_val, action, "NO-ACK", f"应答 {reply!r}")
    log.warning(f"[串口无应答] {port_name} 期望 {expect}，收到 {reply!r}")
    if reply:
        reason = f"板子回了 '{reply}'，与期望的 {expect} 不一致（下位机可能是旧固件）"
    else:
        reason = ("等不到任何应答：确认 TX/RX 是否交叉接、板子是否已烧这个 demo、"
                  f"波特率是否 {SERIAL_BAUD}")
    return False, (f"[未确认生效] 0x{byte_val:02X}（{desc}）已发出，但没有拿到预期应答。\n"
                   f"{reason}")


# ============ 供 test_skill 调用的入口（不注册为 tool）============
def motor_action(action: str) -> tuple[bool, str]:
    """action 只能是 MOTOR_CMD 里的键（RUN / STOP），其余一律拒绝。
    返回 (是否生效, 文本)；写成功不算生效，必须读到板子应答。"""
    return _send_byte(action)


# ============ 工具：查串口（唯一保留给 LLM 的串口相关工具）============
@tool
def serial_list_ports() -> str:
    """
    列出本机所有可用串口（COMx）。
    适用场景：用户问"板子接哪个口"、串口打不开要排查时调用。
    不适用：用户没有提到串口/硬件连接问题时，不要调用。
    """
    if _import_serial() is None:
        return "[环境错误] 未安装 pyserial，请执行：py -m pip install pyserial"
    try:
        ports = _list_serial_ports()
    except Exception as e:
        return f"[环境错误] 枚举串口失败：{e}"
    if not ports:
        return "[无可用串口] 检查 USB 线是否插好、驱动是否装（CH340/CP2102）"
    return "[可用串口]\n" + "\n".join(f"- {p.device}  {p.description}" for p in ports)
