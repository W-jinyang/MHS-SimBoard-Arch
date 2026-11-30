"""
Skill：指示灯（板载 LED，PC13）—— 亮 / 灭 / 翻转 / 查状态 / 循环闪烁

这一层只做"指示灯"这一件事，和测试脚本执行层（test_skill）分开：
    led_on / led_off / led_toggle / led_status   —— 单次动作
    led_blink                                     —— 按次数 + 周期循环闪烁

字节协议（下位机状态机，115200 8N1）：
    0x01→ON  0x02→OFF  0x03→TOGGLE  0x00→STATE
每一步都必须读到板子应答才算生效；闪烁时每个半周期都校验，中途断了立刻停并还原。

安全边界：字节写死在 config.MOTOR_CMD，LLM 只能填「次数 / 周期 / 结束状态」，
且这些参数都有上限（最多 50 次、总时长 ≤ 30s），不会把板子刷成高频翻转。
"""
from __future__ import annotations

import time
from datetime import datetime

from langchain.tools import tool

from config import MOTOR_CMD, SERIAL_BAUD, SERIAL_TIMEOUT
from skill_base import log
from skills.serial_skill import (
    _import_serial, _read_reply, _write_led_state, _write_tx_log, current_port,
)

MAX_TIMES = 50
MIN_PERIOD_MS, MAX_PERIOD_MS = 100, 2000
MAX_TOTAL_MS = 30_000


# ============ 底层 ============
def _gate() -> str:
    """复用 test_skill 的串口门禁：没确认过真实存在的口，一律不动硬件"""
    from skills.test_skill import _port_gate
    return _port_gate()


def _open_port():
    """返回 (串口对象, 口名)；失败抛 RuntimeError（文案里已经包含原因）"""
    gate = _gate()
    if gate:
        raise RuntimeError(gate)
    name = current_port()
    if not name:
        raise RuntimeError("[没有串口] 先在界面确认板子接在哪个口（set_test_port），再操作指示灯。")
    serial_mod = _import_serial()
    if serial_mod is None:
        raise RuntimeError("[环境错误] 未安装 pyserial：py -m pip install pyserial")
    try:
        ser = serial_mod.Serial(port=name, baudrate=SERIAL_BAUD,
                                timeout=SERIAL_TIMEOUT, write_timeout=SERIAL_TIMEOUT)
        ser.reset_input_buffer()
        return ser, name
    except Exception as e:
        raise RuntimeError(f"[串口异常] {name} 打开失败：{e}")


def _cmd(ser, action: str) -> str:
    """发一个动作字节并读应答；返回应答正文（空串=没应答）"""
    byte_val = MOTOR_CMD[action]["byte"]
    ser.write(bytes([byte_val]))
    ser.flush()
    return _read_reply(ser)


def _hit(reply: str, expect: str) -> bool:
    return bool(reply) and reply.upper().startswith(expect)


def _single(action: str) -> str:
    """单次动作的统一实现（on/off/toggle/status 都走这里）"""
    expect = MOTOR_CMD[action]["expect"]
    desc = MOTOR_CMD[action]["desc"]
    try:
        ser, name = _open_port()
    except RuntimeError as e:
        return str(e)
    try:
        reply = _cmd(ser, action)
    finally:
        ser.close()

    if not _hit(reply, expect):
        _write_tx_log(MOTOR_CMD[action]["byte"], action, "NO-ACK", f"应答 {reply!r}")
        return (f"[未确认生效] {name} 已发出 {desc} 指令，但没有拿到预期应答。\n"
                f"确认 TX/RX 是否交叉、波特率是否 {SERIAL_BAUD}、板子是否在跑这个 demo。")

    if action == "STATUS":
        st = "ON" if reply.upper().endswith("ON") else "OFF"
    elif action == "TOGGLE":
        st = "ON" if reply.upper().endswith("ON") else "OFF"
    else:
        st = "ON" if action == "RUN" else "OFF"
    _write_tx_log(MOTOR_CMD[action]["byte"], action, "OK", f"应答 {reply}")
    _write_led_state(st, reply, "真实串口")
    return f"[已生效] {name} · {desc} · 板子应答：{reply}"


# ============ 工具：单次动作 ============
@tool
def led_on() -> str:
    """点亮指示灯（板载 LED 亮），需先确认串口。
    适用：用户说"开灯/点亮/把灯打开"。
    不适用：用户要闪几下（用 led_blink）、或只是问状态（用 led_status）。"""
    return _single("RUN")


@tool
def led_off() -> str:
    """熄灭指示灯（板载 LED 灭），需先确认串口。
    适用：用户说"关灯/熄灯/把灯关掉"。
    不适用：用户要闪几下（用 led_blink）、或只是问状态（用 led_status）。"""
    return _single("STOP")


@tool
def led_toggle() -> str:
    """翻转指示灯（亮→灭、灭→亮），板子回 TOGGLE:ON/TOGGLE:OFF 才算生效。
    适用：用户说"来回切一下/翻转/反一下"。
    不适用：用户说清楚要亮还是要灭时，直接用 led_on / led_off。"""
    return _single("TOGGLE")


@tool
def led_status() -> str:
    """查询指示灯当前状态（板子回 STATE:ON / STATE:OFF），不改变灯的状态。
    适用：用户问"灯现在什么状态/亮着没/检查指示灯"。
    不适用：用户没问状态时不要调用。"""
    return _single("STATUS")


# ============ 工具：循环闪烁 ============
@tool
def led_blink(times: int = 3, period_ms: int = 500, final: str = "restore") -> str:
    """让指示灯循环闪烁：亮 period_ms/2 毫秒、灭 period_ms/2 毫秒，重复 times 次。
    times：闪几下，1–50；period_ms：一个完整亮灭周期的毫秒数，100–2000（快闪约 200，慢闪约 800）；
    final：闪完留在什么状态，"restore"=还原成闪之前的状态（默认）、"on"=留在亮、"off"=留在灭。
    适用：用户说"闪几下/闪烁/快闪/慢慢闪几下"。
    不适用：用户只想亮着或灭着（用 led_on / led_off），或只是问状态（用 led_status）。
    每一步都读板子应答，中途没有应答会立即停手并尽量还原。"""
    # ---- 参数校验（越界一律拒绝，不猜用户意图）----
    try:
        times = int(times)
        period_ms = int(period_ms)
    except Exception:
        return "[参数错误] times 和 period_ms 必须是整数，例如 times=3, period_ms=500"
    if not (1 <= times <= MAX_TIMES):
        return f"[参数错误] times 必须在 1–{MAX_TIMES} 之间（收到 {times}）"
    if not (MIN_PERIOD_MS <= period_ms <= MAX_PERIOD_MS):
        return f"[参数错误] period_ms 必须在 {MIN_PERIOD_MS}–{MAX_PERIOD_MS} 之间（收到 {period_ms}）"
    if times * period_ms > MAX_TOTAL_MS:
        return (f"[参数错误] 总时长 {times * period_ms}ms 超过上限 {MAX_TOTAL_MS}ms，"
                f"减少次数或缩短周期")
    final = (final or "restore").strip().lower()
    if final not in ("restore", "on", "off"):
        return "[参数错误] final 只能是 restore / on / off"

    try:
        ser, name = _open_port()
    except RuntimeError as e:
        return str(e)

    before = ""          # 闪之前的真实状态（查询得到）
    on_acks = off_acks = 0
    fail_at = ""
    t0 = time.perf_counter()
    half = period_ms / 2000.0
    try:
        r = _cmd(ser, "STATUS")
        if _hit(r, "STATE:"):
            before = "ON" if r.upper().endswith("ON") else "OFF"
        else:
            return (f"[未确认生效] {name} 查询状态没有应答，闪烁未开始。\n"
                    f"确认板子是否在跑这个 demo、波特率是否 {SERIAL_BAUD}")

        for i in range(1, times + 1):
            r_on = _cmd(ser, "RUN")
            if not _hit(r_on, "ON"):
                fail_at = f"第 {i} 次点亮无应答（{r_on!r}）"
                break
            on_acks += 1
            time.sleep(half)

            r_off = _cmd(ser, "STOP")
            if not _hit(r_off, "OFF"):
                fail_at = f"第 {i} 次熄灭无应答（{r_off!r}）"
                break
            off_acks += 1
            time.sleep(half)
    finally:
        # ---- 收尾：按 final 决定停在哪个状态（失败时也尽量还原）----
        target = before if final == "restore" and before else ("ON" if final == "on" else "OFF")
        if fail_at:
            target = before or "OFF"
        try:
            _cmd(ser, "RUN" if target == "ON" else "STOP")
        except Exception:
            pass
        ser.close()

    elapsed = (time.perf_counter() - t0) * 1000
    done = on_acks if off_acks >= on_acks else off_acks
    _write_tx_log(MOTOR_CMD["RUN"]["byte"], "BLINK",
                  "OK" if not fail_at else "NO-ACK",
                  f"{done}/{times} 次 · {period_ms}ms · 结束 {target}")
    _write_led_state(target, f"BLINK {done}/{times}", "真实串口")
    log.info(f"[指示灯] 闪烁 {done}/{times} 次，{period_ms}ms，结束 {target}")

    head = (f"[闪烁{'完成' if not fail_at else '中断'}] {name} · {done}/{times} 次 · "
            f"周期 {period_ms}ms · 实耗 {elapsed:.0f}ms")
    lines = [head,
             f"应答证据：点亮 ON {on_acks} 次 / 熄灭 OFF {off_acks} 次",
             f"结束状态：{'亮' if target == 'ON' else '灭'}"
             f"{'（已还原到闪烁前）' if final == 'restore' and not fail_at else ''}"]
    if fail_at:
        lines.insert(1, f"中断原因：{fail_at}；已尝试停到安全状态")
    return "\n".join(lines)
