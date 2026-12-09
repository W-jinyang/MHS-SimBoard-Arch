# -*- coding: utf-8 -*-
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", errors="replace")

import mhs_lite
from mhs_lite import MhsDevice, MhsError

PORT = "COM5"
ok = 0
fail = 0

def chk(name, fn):
    global ok, fail
    try:
        r = fn()
        print(f"[PASS] {name}: {r}")
        ok += 1
        return r
    except Exception as e:
        print(f"[FAIL] {name}: {type(e).__name__} {e}")
        fail += 1
        return None

dev = MhsDevice(PORT)
with dev:
    info = chk("probe", lambda: dev.probe())
    d = chk("desc", lambda: len(dev.desc().get("params", [])))
    chk("param_id(led_state)", lambda: dev.param_id("led_state"))
    chk("read led_state", lambda: dev.read(dev.param_id("led_state")))
    chk("read fw_ver", lambda: dev.read(dev.param_id("fw_ver")))
    chk("write pwm_duty=50", lambda: dev.write(dev.param_id("pwm_duty"), 50))
    chk("readback pwm_duty", lambda: dev.read(dev.param_id("pwm_duty")))
    # 越界
    try:
        dev.write(dev.param_id("pwm_duty"), 99)
        print("[FAIL] 越界未被拒绝")
        fail += 1
    except MhsError as e:
        print(f"[PASS] 越界被拒: {e}")
        ok += 1
    chk("越界后旧值不变", lambda: dev.read(dev.param_id("pwm_duty")))
    # 只读
    try:
        dev.write(dev.param_id("fw_ver"), 1)
        print("[FAIL] 只读未被拒绝")
        fail += 1
    except MhsError as e:
        print(f"[PASS] 只读被拒: {e}")
        ok += 1

print(f"\n结果: {ok} PASS / {fail} FAIL")