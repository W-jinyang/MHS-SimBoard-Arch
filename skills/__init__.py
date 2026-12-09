"""skills 包：统一导出所有 Skill，新增Skill在这里注册一次即可"""
from .time_skill import get_current_time
from .calc_skill import calculate
from .file_skill import read_file, list_files, write_file
from .serial_skill import serial_list_ports
from .led_skill import led_on, led_off, led_toggle, led_status, led_blink
from .mhs_skill import (
    mhs_probe, mhs_desc, mhs_read, mhs_write,
    mhs_claim, mhs_heartbeat, mhs_release, mhs_lease_status,
)
from .test_skill import (
    list_scripts, read_script, run_test, read_result,
    set_test_port, get_test_port,
)

skill_list = [
    get_current_time,
    calculate,
    read_file,
    list_files,
    write_file,
    # ---- 串口门禁（测试执行的前置条件）----
    serial_list_ports,
    set_test_port,
    get_test_port,
    # ---- 测试脚本执行层（Agent 主线）----
    # 电机已并入 run_test：run_test("motor_start") / run_test("motor_stop")
    list_scripts,
    read_script,
    run_test,
    read_result,
    # ---- 指示灯 skill（含循环闪烁）----
    led_on,
    led_off,
    led_toggle,
    led_status,
    led_blink,
    # ---- MHS-Lite 设备协议（自描述 + 受控读写）----
    mhs_probe,
    mhs_desc,
    mhs_read,
    mhs_write,
    # ---- 租约（二期）----
    mhs_claim,
    mhs_heartbeat,
    mhs_release,
    mhs_lease_status,
]

__all__ = ["skill_list"]
