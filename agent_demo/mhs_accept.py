# -*- coding: utf-8 -*-
"""
mhs_accept.py —— MHS-Lite 一期验收（帧层 + PROBE + GET_DESC + READ/WRITE）

用法：
    py mhs_accept.py            # 默认 COM5
    py mhs_accept.py COM7

它做的事情，就是你的手该做但不用手做的那些：
    L1  PROBE 能不能回
    L2  GET_DESC 全量拉下来，CRC32 对不对
    L3  READ 能不能读到合理值
    L4  WRITE 能不能写到、能不能回读
    L4' WRITE 越界必须被拒，且旧值不变
    L4'' WRITE 只读参数必须被拒
    L5  坏 CRC 必须回 ERROR，且紧接着的好帧还能通（状态机回位）
    L6  半包：一帧拆两段发
    L7  粘包：两帧背靠背发

判据不是「能通」，是「能通 + 能拒 + 拒完能恢复」。
"""
import sys
import time
import zlib

try:
    import serial
except ImportError:
    print("缺 pyserial：py -m pip install pyserial")
    sys.exit(1)

HEAD = 0x7E
DEV_ID_EXPECT = 4660

# ---------- 帧工具 ----------
def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def build(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    body = bytes([cmd, seq]) + len(payload).to_bytes(2, "little") + payload
    return bytes([HEAD]) + body + crc16(body).to_bytes(2, "little")


def read_frame(ser, timeout=1.5):
    """搜 0x7E → 读头 → 读载荷+CRC → 校验。超时返回 None"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        b = ser.read(1)
        if not b:
            continue
        if b[0] != HEAD:
            continue
        rest = ser.read(4)
        if len(rest) < 4:
            continue
        ln = rest[2] | (rest[3] << 8)
        if ln > 1024:
            continue
        body = ser.read(ln)
        tail = ser.read(2)
        if len(body) < ln or len(tail) < 2:
            continue
        got = tail[0] | (tail[1] << 8)
        calc = crc16(bytes([rest[0], rest[1]]) + bytes([rest[2], rest[3]]) + body)
        if got != calc:
            continue
        return {"cmd": rest[0], "seq": rest[1], "pl": body}
    return None


class Result:
    def __init__(self):
        self.rows = []

    def add(self, name, ok, detail=""):
        self.rows.append((name, ok, detail))
        print(f"[{'PASS' if ok else 'FAIL'}] {name:<24} {detail}")

    def summary(self):
        bad = [r for r in self.rows if not r[1]]
        print("-" * 66)
        print(f"合计 {len(self.rows)} 项，通过 {len(self.rows) - len(bad)}，失败 {len(bad)}")
        return 0 if not bad else 2


def hexs(b: bytes, limit=24) -> str:
    s = " ".join(f"{x:02X}" for x in b)
    return s if len(b) <= limit else s[: limit * 3] + " …"


def main() -> int:
    port = sys.argv[1] if len(sys.argv) > 1 else "COM5"
    print(f"=== MHS-Lite 验收 @ {port} 115200 8N1 ===")
    try:
        ser = serial.Serial(port=port, baudrate=115200, timeout=0.05, write_timeout=1)
    except Exception as e:
        print(f"[FATAL] 打开 {port} 失败：{e}")
        return 1

    R = Result()
    seq = 0

    def next_seq():
        nonlocal seq
        seq = (seq + 1) & 0xFF
        return seq

    try:
        ser.reset_input_buffer()
        time.sleep(0.2)
        ser.reset_input_buffer()          # 吃掉上电的 READY

        # ---------- L1 PROBE ----------
        s = next_seq()
        ser.write(build(0x01, s, b"MHS1"))
        ser.flush()
        f = read_frame(ser)
        if not f:
            R.add("L1 PROBE", False, "无应答（检查接线/波特率/固件是否烧进去）")
            return R.summary()
        ok = (f["cmd"] == 0x81 and f["seq"] == s and len(f["pl"]) == 16)
        dev_id = int.from_bytes(f["pl"][0:2], "little") if ok else -1
        R.add("L1 PROBE", ok and dev_id == DEV_ID_EXPECT,
              f"cmd=0x{f['cmd']:02X} 载荷={len(f['pl'])}B dev_id={dev_id}")
        if not ok:
            return R.summary()

        desc_total = int.from_bytes(f["pl"][0:2], "little")     # 占位，下面 GET_DESC 会给真值
        desc_crc = int.from_bytes(f["pl"][9:13], "little")
        cap = int.from_bytes(f["pl"][5:9], "little")
        R.add("L1 cap_bits", True, f"0x{cap:08X}  digest={list(f['pl'][13:16])}")

        # ---------- L2 GET_DESC ----------
        blob = bytearray()
        total = None
        crc_all = None
        for _ in range(40):
            off = len(blob)
            s = next_seq()
            ser.write(build(0x02, s, off.to_bytes(2, "little") + (256).to_bytes(2, "little")))
            ser.flush()
            f = read_frame(ser)
            if not f or f["cmd"] != 0x82:
                R.add("L2 GET_DESC", False, f"off={off} 没有 DESC_CHUNK")
                return R.summary()
            total = int.from_bytes(f["pl"][0:2], "little")
            crc_all = int.from_bytes(f["pl"][4:8], "little")
            blob += f["pl"][8:]
            if len(blob) >= total:
                break
        calc = zlib.crc32(bytes(blob)) & 0xFFFFFFFF
        ok = (len(blob) == total) and (calc == crc_all) and (crc_all == desc_crc)
        R.add("L2 GET_DESC", ok,
              f"{len(blob)}/{total}B  CRC32 0x{calc:08X} vs PROBE 0x{desc_crc:08X}")
        if ok:
            import json
            try:
                mf = json.loads(blob.decode("utf-8"))
                R.add("L2 manifest 可解析", True,
                      f"{len(mf['params'])} 个参数 {[p['name'] for p in mf['params']]}")
            except Exception as e:
                R.add("L2 manifest 可解析", False, str(e))

        # ---------- L3 READ ----------
        for pid, name in ((1, "led_state"), (3, "uptime_s"), (4, "err_crc"), (5, "fw_ver")):
            s = next_seq()
            ser.write(build(0x06, s, bytes([pid])))
            ser.flush()
            f = read_frame(ser)
            ok = bool(f) and f["cmd"] == 0x86 and f["pl"][0] == pid
            val = int.from_bytes(f["pl"][1:5], "little", signed=True) if ok else None
            R.add(f"L3 READ {name}", ok, f"= {val}")

        # ---------- L4 WRITE 正常 ----------
        s = next_seq()
        ser.write(build(0x07, s, bytes([6]) + (50).to_bytes(4, "little", signed=True)))
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0x87 and f["pl"][1] == 0
        rb = int.from_bytes(f["pl"][3:7], "little", signed=True) if ok else None
        R.add("L4 WRITE pwm_duty=50", ok and rb == 50,
              f"result={f['pl'][1] if f else '?'} state={f['pl'][2] if f else '?'} 回读={rb}")

        # ---------- L4' WRITE 越界（hard.max=85）----------
        s = next_seq()
        ser.write(build(0x07, s, bytes([6]) + (99).to_bytes(4, "little", signed=True)))
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0xE0 and f["pl"][0] == 0x07
        R.add("L4' 越界必须拒", ok, f"cmd=0x{f['cmd']:02X} code=0x{f['pl'][0]:02X}" if f else "无应答")

        # 越界之后旧值必须没变
        s = next_seq()
        ser.write(build(0x06, s, bytes([6])))
        ser.flush()
        f = read_frame(ser)
        v = int.from_bytes(f["pl"][1:5], "little", signed=True) if f else None
        R.add("L4' 越界不改旧值", v == 50, f"pwm_duty 仍为 {v}（应为 50）")

        # ---------- L4'' WRITE 只读 ----------
        s = next_seq()
        ser.write(build(0x07, s, bytes([3]) + (1).to_bytes(4, "little", signed=True)))
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0xE0 and f["pl"][0] == 0x05
        R.add("L4'' 只读必须拒", ok, f"code=0x{f['pl'][0]:02X}" if f else "无应答")

        # ---------- L5 坏 CRC ----------
        bad = bytearray(build(0x01, next_seq(), b"MHS1"))
        bad[-1] ^= 0xFF
        ser.write(bytes(bad))
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0xE0 and f["pl"][0] == 0x01
        R.add("L5 坏CRC必须拒", ok, f"code=0x{f['pl'][0]:02X}" if f else "无应答（被静默吞了）")

        # ---------- L5' 拒完必须恢复 ----------
        s = next_seq()
        ser.write(build(0x01, s, b"MHS1"))
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0x81
        R.add("L5' 拒后能恢复", ok, "第二帧正常应答" if ok else "卡住了：状态机没回位")

        # ---------- L6 半包 ----------
        s = next_seq()
        fr = build(0x01, s, b"MHS1")
        ser.write(fr[:5])
        ser.flush()
        time.sleep(0.05)                  # 远小于 100ms 超时
        ser.write(fr[5:])
        ser.flush()
        f = read_frame(ser)
        ok = bool(f) and f["cmd"] == 0x81 and f["seq"] == s
        R.add("L6 半包重组", ok, "拆两段仍能解析" if ok else "分了两次发就解析不了")

        # ---------- L7 粘包 ----------
        s1, s2 = next_seq(), next_seq()
        ser.write(build(0x01, s1, b"MHS1") + build(0x01, s2, b"MHS1"))
        ser.flush()
        f1 = read_frame(ser)
        f2 = read_frame(ser)
        ok = bool(f1) and bool(f2) and f1["seq"] == s1 and f2["seq"] == s2
        R.add("L7 粘包拆帧", ok, f"两帧各回一次 seq={s1},{s2}")

        # ---------- 收尾：灯恢复成灭 ----------
        s = next_seq()
        ser.write(build(0x07, s, bytes([1]) + (0).to_bytes(4, "little", signed=True)))
        ser.flush()
        read_frame(ser)

    finally:
        ser.close()

    return R.summary()


if __name__ == "__main__":
    sys.exit(main())