# -*- coding: utf-8 -*-
"""租约功能真机验收（二期）：不走大模型，直接打协议库"""
import sys
import time

from mhs_lite import MhsDevice, MhsError, MhsTimeout

PORT = sys.argv[1] if len(sys.argv) > 1 else "COM5"
HOST = 0x4147454E

ok = 0
bad = 0


def check(name, fn):
    global ok, bad
    try:
        detail = fn()
        ok += 1
        print(f"  [PASS] {name}　{detail or ''}")
    except AssertionError as e:
        bad += 1
        print(f"  [FAIL] {name}　断言失败：{e}")
    except Exception as e:
        bad += 1
        print(f"  [FAIL] {name}　{type(e).__name__}: {e}")


print("=" * 66)
print(f"租约验收　端口 {PORT}")
print("=" * 66)

# ---- 1. PROBE 能力位 ----
with MhsDevice(PORT) as dev:
    info = dev.probe()
    caps = info["capabilities"]

    def t1():
        assert "CLAIM" in caps, f"能力位里没有 CLAIM，实际 {caps}"
        assert "RELEASE" in caps, f"能力位里没有 RELEASE，实际 {caps}"
        return f"cap_bits=0x{info['cap_bits']:02X} {caps}"
    check("L1 PROBE 上报 CLAIM/RELEASE 能力", t1)

    # ---- 2. CLAIM 成功 ----
    state = {}

    def t2():
        r = dev.claim(lease_ms=3000, host_id=HOST)
        state["lid"] = r["lease_id"]
        assert r["lease_id"] >= 1, f"票号异常 {r}"
        # 灯亮着接管过来就是 RUNNING，灯灭才是 READY —— 两者都合法
        assert r["state"] in ("READY", "RUNNING"), f"接管后状态应为 READY/RUNNING，实际 {r['state']}"
        assert len(r["snapshot"]) >= 6, f"快照不完整 {r['snapshot']}"
        return f"lease_id={r['lease_id']} state={r['state']} 快照{len(r['snapshot'])}项"
    check("L2 CLAIM 拿到租约 + 状态快照", t2)

    # ---- 3. 重复 CLAIM 应 BUSY ----
    def t3():
        try:
            dev.claim(lease_ms=3000, host_id=0x11111111)
        except MhsError as e:
            assert e.code == 0x03, f"应为 BUSY(0x03)，实际 0x{e.code:02X}"
            return f"被拒 code=0x03 BUSY detail={getattr(e, 'detail', 0)}"
        raise AssertionError("重复 CLAIM 居然成功了，互斥没生效")
    check("L3 已被占用时再 CLAIM 被拒（互斥）", t3)

    # ---- 4. 有租约时无票 WRITE 应 NO_LEASE ----
    def t4():
        saved = dev.lease_id
        dev.lease_id = None
        try:
            dev.write("led_state", 1)
        except MhsError as e:
            dev.lease_id = saved
            assert e.code == 0x04, f"应为 NO_LEASE(0x04)，实际 0x{e.code:02X}"
            return f"被拒 code=0x04 NO_LEASE"
        dev.lease_id = saved
        raise AssertionError("无票 WRITE 居然成功了，锁没生效")
    check("L4 被接管后无票 WRITE 被拒（锁生效）", t4)

    # ---- 5. 带票 WRITE 成功 ----
    def t5():
        r = dev.write("led_state", 1)
        assert r["result"] == 0, f"result 非 0：{r}"
        assert r["value"] == 1, f"回读值不对：{r}"
        return f"回读 {r['value']} state={r['state']}"
    check("L5 带票 WRITE 成功（灯应亮）", t5)

    # ---- 6. HEARTBEAT 续期 ----
    def t6():
        r = dev.heartbeat()
        assert r["remaining_ms"] > 0, f"剩余时间异常 {r}"
        return f"剩余 {r['remaining_ms']}ms state={r['state']}"
    check("L6 HEARTBEAT 续租", t6)

    # ---- 7. 短租约超时自动回落 ----
    def t7():
        dev.release()                        # 先清掉，重新拿一张 500ms 的短票
        r = dev.claim(lease_ms=500, host_id=HOST)
        lid = r["lease_id"]
        time.sleep(1.0)                      # 故意不发心跳，等它过期
        saved = dev.lease_id
        dev.lease_id = None                  # 拿无票写：若已回落 AUTO 就能成功
        try:
            w = dev.write("led_state", 0)
            assert w["result"] == 0
            return f"票 {lid} 已超时作废，无票 WRITE 恢复可用（灯应闪 7 下）"
        finally:
            dev.lease_id = saved
    check("L7 租约超时自动回落 AUTO", t7)

    # ---- 8. RELEASE 交还 ----
    def t8():
        r = dev.claim(lease_ms=3000, host_id=HOST)
        lid = r["lease_id"]
        assert dev.release() is True, "RELEASE 失败"
        assert dev.lease_id is None, "本地票没清"
        # 交还后再无票写，应成功
        w = dev.write("led_state", 1)
        assert w["result"] == 0
        return f"票 {lid} 已交还，无票 WRITE 恢复（灯应闪 8 下后亮）"
    check("L8 RELEASE 交还后恢复 AUTO", t8)

    # ---- 9. 拿废票续租应被拒 ----
    def t9():
        try:
            dev.lease_id = 9999
            dev.heartbeat()
        except MhsError as e:
            assert e.code == 0x04, f"应为 NO_LEASE(0x04)，实际 0x{e.code:02X}"
            return f"被拒 code=0x04 detail={getattr(e, 'detail', 0)}"
        finally:
            dev.lease_id = None
        raise AssertionError("拿不存在的票续租居然成功了")
    check("L9 废票 HEARTBEAT 被拒", t9)

print("-" * 66)
print(f"结果：{ok} 通过 / {bad} 失败 / 共 {ok + bad} 项")
print("=" * 66)
sys.exit(0 if bad == 0 else 1)