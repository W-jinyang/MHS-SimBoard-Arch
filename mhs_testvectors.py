# -*- coding: utf-8 -*-
"""MHS-Lite 协议：标准测试向量 + 固定测试帧生成
用途：① 校验固件 CRC 实现是否正确（不上串口）② 手动/脚本发帧验证协议
"""
import zlib


def crc16_ccitt_false(data: bytes) -> int:
    """CRC-16/CCITT-FALSE: poly 0x1021, init 0xFFFF, 不反射, xorout 0"""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def frame(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    body = bytes([cmd, seq]) + len(payload).to_bytes(2, "little") + payload
    return b"\x7e" + body + crc16_ccitt_false(body).to_bytes(2, "little")


def hexs(b: bytes) -> str:
    return " ".join(f"{x:02X}" for x in b)


print("=" * 60)
print("【L0】CRC 算法标准校验值 —— 写进固件上电自检，不用串口")
print("=" * 60)
print(f'CRC16-CCITT-FALSE("123456789") = 0x{crc16_ccitt_false(b"123456789"):04X}   (标准答案 0x29B1)')
print(f'CRC32-zlib("123456789")        = 0x{zlib.crc32(b"123456789") & 0xFFFFFFFF:08X}  (标准答案 0xCBF43926)')

print()
print("=" * 60)
print("【L1】固定测试帧 —— 直接抄进串口助手（HEX 模式）")
print("=" * 60)

probe = frame(0x01, 0x00, b"MHS1")
print(f"① PROBE            ({len(probe)}B): {hexs(probe)}")

get_desc = frame(0x02, 0x01, b"\x00\x00\x00\x01")          # offset=0, len=256
print(f"② GET_DESC off=0   ({len(get_desc)}B): {hexs(get_desc)}")

read_p1 = frame(0x06, 0x02, b"\x01")                        # param_id=1
print(f"③ READ  param=1    ({len(read_p1)}B): {hexs(read_p1)}")

write_p1 = frame(0x07, 0x03, b"\x01" + (350).to_bytes(4, "little", signed=True))  # 35.0°C (scale 0.1)
print(f"④ WRITE param=1=35.0 ({len(write_p1)}B): {hexs(write_p1)}")

bad = bytearray(frame(0x01, 0x04, b"MHS1"))
bad[-1] ^= 0xFF                                             # 故意把 CRC 高字节改坏
print(f"⑤ 坏 CRC 的 PROBE  ({len(bad)}B): {hexs(bytes(bad))}   ← 必须回 ERROR 0x01")

print()
print("=" * 60)
print("【期望应答】板子应该回什么（LEN 小端，CRC 同口径）")
print("=" * 60)


def ack_preview(cmd, seq, payload, tag):
    f = frame(cmd, seq, payload)
    print(f"{tag}: {hexs(f)}")


# PROBE_ACK: dev_id=0x1234, hw_rev=2, fw_ver=0x0103, cap=0x3F, desc_crc, digest3
desc_crc = zlib.crc32(b'{"schema":"mhs-lite/1"}') & 0xFFFFFFFF
probe_ack = (0x1234).to_bytes(2, "little") + bytes([2]) + (0x0103).to_bytes(2, "little") \
    + (0x3F).to_bytes(4, "little") + desc_crc.to_bytes(4, "little") + bytes([90, 85, 60])
ack_preview(0x81, 0x00, probe_ack, f"① PROBE_ACK (16B 载荷, desc_crc=0x{desc_crc:08X})")

ack_preview(0x86, 0x02, b"\x01" + (350).to_bytes(4, "little", signed=True), "③ READ_ACK param=1=35.0")
ack_preview(0x87, 0x03, b"\x01" + bytes([0]) + bytes([2]) + (350).to_bytes(4, "little", signed=True),
            "④ WRITE_ACK param=1 ok, state=READY(2), val=35.0")
ack_preview(0xE0, 0x04, bytes([0x01, 0x00]), "⑤ ERROR code=0x01 帧错误")