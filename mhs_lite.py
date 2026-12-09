# -*- coding: utf-8 -*-
"""
MHS-Lite v1 —— 主机侧协议实现（纯协议库，不含任何 LLM 相关的东西）

设计原则：
    1. 一个字节都不从模型来。模型只能说「把 pwm_duty 设成 90」，
       拼帧、算 CRC、等应答全在这里做死。
    2. 设备说什么就是什么。设备回 ERR_LIMIT，这里就抛 MhsError，
       绝不"帮用户圆回来"说已经设置成功。
    3. 严格一问一答。收到完整应答才发下一帧 —— 固件那边 USART1 只有 1 字节
       硬件缓冲，粘包会丢字节。

用法：
    with MhsDevice("COM5") as dev:
        print(dev.probe())
        print(dev.read("led_state"))
        dev.write("pwm_duty", 50)
"""
from __future__ import annotations

import json
import time
import zlib

# ---------------- 协议常量 ----------------
HEAD = 0x7E

CMD_PROBE = 0x01
CMD_GET_DESC = 0x02
CMD_CLAIM = 0x03          # 申请接管（拿租约）
CMD_HEARTBEAT = 0x04      # 心跳续租
CMD_RELEASE = 0x05        # 主动交还
CMD_READ = 0x06
CMD_WRITE = 0x07

RSP_PROBE_ACK = 0x81
RSP_DESC_CHUNK = 0x82
RSP_CLAIM_ACK = 0x83
RSP_HB_ACK = 0x84
RSP_RELEASE_ACK = 0x85
RSP_READ_ACK = 0x86
RSP_WRITE_ACK = 0x87

# 设备状态：1 是二期新增的「已接管但还没动执行器」
STATE_TEXT = {0: "IDLE", 1: "READY", 2: "RUNNING", 4: "FAULT"}
RSP_ERROR = 0xE0

MAX_PAYLOAD = 288

# 错误码 -> 人话。和 manifest 里的 errors 字段保持一致
ERR_TEXT = {
    0x01: "帧错误或 CRC 错（数据在传输中被破坏了）",
    0x02: "设备不认识这个命令（协议版本不匹配）",
    0x03: "设备忙，暂时接不了新命令",
    0x04: "没有有效租约（你还没有申请接管这块板子）",
    0x05: "参数不存在，或者这个参数是只读的",
    0x06: "当前设备状态不允许这个操作（设备处于 FAULT）",
    0x07: "数值超出设备允许范围，被拒绝，旧值未被改动",
    0x08: "设备报告硬件故障",
}


# ---------------- 异常 ----------------
class MhsError(RuntimeError):
    """设备明确回了一个 ERR 帧。这一条不是通信失败，是设备拒绝执行。"""

    def __init__(self, code: int, detail: int = 0):
        self.code = code
        self.detail = detail
        super().__init__(f"[设备拒绝 0x{code:02X}] {ERR_TEXT.get(code, '未知错误')}")


class MhsTimeout(RuntimeError):
    """设备没有应答。这才是通信层面的失败。"""


# ---------------- 工具函数 ----------------
def crc16(data: bytes) -> int:
    """CRC16-CCITT-FALSE：poly 0x1021 / init 0xFFFF / 不反射 / 无 xorout"""
    crc = 0xFFFF
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if crc & 0x8000 else (crc << 1) & 0xFFFF
    return crc


def build_frame(cmd: int, seq: int, payload: bytes = b"") -> bytes:
    """按协议拼一帧：7E | CMD | SEQ | LEN(2) | PAYLOAD | CRC16(2)"""
    if len(payload) > MAX_PAYLOAD:
        raise ValueError(f"payload 太长：{len(payload)} > {MAX_PAYLOAD}")
    body = bytes([cmd, seq]) + len(payload).to_bytes(2, "little") + payload
    return bytes([HEAD]) + body + crc16(body).to_bytes(2, "little")


# ---------------- 设备对象 ----------------
class MhsDevice:
    """一块 MHS-Lite 设备。每次 with 进去重新打开串口，用完就关。"""

    def __init__(self, port: str, baud: int = 115200, timeout: float = 0.6):
        try:
            import serial  # 延迟导入：没有 pyserial 时给清楚的报错
        except ImportError:
            raise RuntimeError("未安装 pyserial：py -m pip install pyserial")
        self.port = port
        self.timeout = timeout
        self._seq = 0
        self._desc = None
        self.lease_id = None      # 手上这张票的号；None 表示还没接管，WRITE 走 5 字节老格式
        try:
            self.ser = serial.Serial(port=port, baudrate=baud, timeout=0.05,
                                     write_timeout=1.0)
        except Exception as e:
            raise RuntimeError(f"[串口异常] {port} 打开失败：{e}")
        # 吃掉上电残留的 READY 文本
        time.sleep(0.05)
        self.ser.reset_input_buffer()

    # ---- 上下文管理 ----
    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def close(self):
        try:
            self.ser.close()
        except Exception:
            pass

    # ---- 帧收发 ----
    def _next_seq(self) -> int:
        self._seq = (self._seq + 1) & 0xFF
        return self._seq

    def _read_frame(self, deadline: float):
        """在 deadline 之前等一帧完整且 CRC 正确的应答，返回 (cmd, seq, payload)"""
        while time.time() < deadline:
            b = self.ser.read(1)
            if not b:
                continue
            if b[0] != HEAD:
                continue                      # 跳过 READY 之类的非帧字节
            rest = self.ser.read(4)           # CMD SEQ LEN_L LEN_H
            if len(rest) < 4:
                continue
            ln = rest[2] | (rest[3] << 8)
            if ln > MAX_PAYLOAD:
                continue
            body = self.ser.read(ln)
            tail = self.ser.read(2)
            if len(body) < ln or len(tail) < 2:
                continue
            crc_rx = tail[0] | (tail[1] << 8)
            crc_ok = crc16(bytes([rest[0], rest[1], rest[2], rest[3]]) + body)
            if crc_ok != crc_rx:
                continue                      # 坏帧直接丢，等下一帧
            return rest[0], rest[1], body
        return None

    def _transact(self, cmd: int, payload: bytes = b"", expect=(), timeout=None):
        """发一帧、等一帧。超时会重发一次（同一命令、新 seq）。
        设备回 ERR 帧时抛 MhsError —— 这是"设备拒绝"，不是"通信失败"。"""
        timeout = timeout or self.timeout
        last_problem = "无应答"

        for _ in range(2):
            seq = self._next_seq()
            self.ser.write(build_frame(cmd, seq, payload))
            self.ser.flush()

            f = self._read_frame(time.time() + timeout)
            if f is None:
                last_problem = f"{timeout:.1f}s 内没有应答"
                continue

            rcmd, rseq, pl = f
            if rcmd == RSP_ERROR:
                code = pl[0] if len(pl) > 0 else 0xFF
                detail = pl[1] if len(pl) > 1 else 0
                raise MhsError(code, detail)

            # 一问一答模式下，seq 必须对得上；对不上说明是上一轮的残留
            if rseq != seq:
                last_problem = f"seq 不匹配（发 {seq} 收 {rseq}）"
                continue
            if rcmd not in expect:
                last_problem = f"意外应答 0x{rcmd:02X}"
                continue
            return pl

        raise MhsTimeout(f"[无应答] 发 0x{cmd:02X} 失败：{last_problem}。"
                         f"检查板子是否上电、TX/RX 是否交叉、波特率是否 115200。")

    # ---------------- 四个业务接口 ----------------
    def probe(self) -> dict:
        """探测设备身份。返回 dev_id / 型号 / 固件版本 / 能力位 / 参数表 CRC32"""
        pl = self._transact(CMD_PROBE, b"MHS1", (RSP_PROBE_ACK,))
        if len(pl) < 16:
            raise MhsTimeout(f"[协议异常] PROBE_ACK 只有 {len(pl)} 字节，应该是 16")
        cap = int.from_bytes(pl[5:9], "little")
        return {
            "dev_id": int.from_bytes(pl[0:2], "little"),
            "hw_rev": pl[2],
            "fw_ver": f"{pl[4]}.{pl[3] >> 4}.{pl[3] & 0x0F}",
            "fw_ver_raw": int.from_bytes(pl[3:5], "little"),
            "cap_bits": cap,
            "capabilities": self._decode_caps(cap),
            "desc_crc32": int.from_bytes(pl[9:13], "little"),
            "digest": list(pl[13:16]),
        }

    @staticmethod
    def _decode_caps(cap: int) -> list:
        names = [(0x01, "PROBE"), (0x02, "GET_DESC"), (0x04, "CLAIM"),
                 (0x08, "READ"), (0x10, "WRITE"), (0x20, "TELEMETRY"),
                 (0x40, "RELEASE")]
        return [n for bit, n in names if cap & bit]

    def desc(self) -> dict:
        """拉取设备参数表（分块），用 CRC32 校验后解析成 JSON。结果会缓存。"""
        if self._desc is not None:
            return self._desc

        blob = bytearray()
        total = None
        crc_expect = None

        for _ in range(64):          # 最多 64 块，防死循环
            off = len(blob)
            pl = self._transact(CMD_GET_DESC,
                                off.to_bytes(2, "little") + (256).to_bytes(2, "little"),
                                (RSP_DESC_CHUNK,))
            if len(pl) < 8:
                raise MhsTimeout(f"[协议异常] DESC_CHUNK 只有 {len(pl)} 字节")
            total = int.from_bytes(pl[0:2], "little")
            crc_expect = int.from_bytes(pl[4:8], "little")
            blob += pl[8:]
            if len(blob) >= total:
                break

        if total is None or len(blob) != total:
            raise MhsTimeout(f"[协议异常] 描述表长度不对：{len(blob)}/{total}")

        crc_got = zlib.crc32(bytes(blob)) & 0xFFFFFFFF
        if crc_got != crc_expect:
            raise MhsTimeout(f"[校验失败] 描述表 CRC32 0x{crc_got:08X} != 设备声明 0x{crc_expect:08X}")

        self._desc = json.loads(blob.decode("utf-8"))
        return self._desc

    def param_id(self, name_or_id) -> int:
        """把 'pwm_duty' 或 '6' 解析成 param_id"""
        if isinstance(name_or_id, int):
            return name_or_id
        s = str(name_or_id).strip()
        if s.isdigit():
            return int(s)
        for p in self.desc().get("params", []):
            if p.get("name") == s:
                return int(p["id"])
        raise KeyError(f"设备没有叫 {s!r} 的参数")

    def read(self, name_or_id) -> int:
        """读一个参数，返回 int32"""
        pid = self.param_id(name_or_id)
        pl = self._transact(CMD_READ, bytes([pid]), (RSP_READ_ACK,))
        if len(pl) < 5:
            raise MhsTimeout(f"[协议异常] READ_ACK 只有 {len(pl)} 字节")
        return int.from_bytes(pl[1:5], "little", signed=True)

    def write(self, name_or_id, value: int) -> dict:
        """写一个参数。设备拒绝时抛 MhsError，成功时返回写后回读值。

        手里有租约时自动补 2 字节 lease_id（7 字节格式）；
        没有租约就走 5 字节老格式 —— 设备端按「有没有人接管」决定要不要验票。
        """
        pid = self.param_id(name_or_id)
        payload = bytes([pid]) + int(value).to_bytes(4, "little", signed=True)
        if self.lease_id is not None:
            payload += int(self.lease_id).to_bytes(2, "little")
        pl = self._transact(CMD_WRITE, payload, (RSP_WRITE_ACK,))
        if len(pl) < 7:
            raise MhsTimeout(f"[协议异常] WRITE_ACK 只有 {len(pl)} 字节")
        return {
            "param_id": pl[0],
            "result": pl[1],
            "state": STATE_TEXT.get(pl[2], str(pl[2])),
            "value": int.from_bytes(pl[3:7], "little", signed=True),
        }

    # ---------------- 租约（二期） ----------------
    def claim(self, lease_ms: int = 3000, host_id: int = 0) -> dict:
        """申请接管。成功记下 lease_id，之后 write 自动带票。

        返回 {"lease_id", "state", "snapshot": {参数名: 值}}
        """
        if not (500 <= int(lease_ms) <= 60000):
            raise ValueError(f"租约时长必须在 500~60000 毫秒，收到 {lease_ms}")
        payload = (int(lease_ms).to_bytes(2, "little")
                   + (int(host_id) & 0xFFFFFFFF).to_bytes(4, "little"))
        pl = self._transact(CMD_CLAIM, payload, (RSP_CLAIM_ACK,))
        if len(pl) < 27:
            raise MhsTimeout(f"[协议异常] CLAIM_ACK 只有 {len(pl)} 字节")
        lid = int.from_bytes(pl[0:2], "little")
        state = pl[2]
        # 快照严格按 param_id 1..6 顺序排，每个 4 字节 int32
        snap = {}
        for i in range(6):
            v = int.from_bytes(pl[3 + i * 4: 7 + i * 4], "little", signed=True)
            snap[f"id{i + 1}"] = v
        # 能对上名字的就换成名字，读起来更像人话
        try:
            for p in self.desc().get("params", []):
                key = f"id{p['id']}"
                if key in snap:
                    snap[p["name"]] = snap.pop(key)
        except Exception:
            pass
        self.lease_id = lid
        return {"lease_id": lid, "state": STATE_TEXT.get(state, str(state)),
                "snapshot": snap}

    def heartbeat(self) -> dict:
        """续租。返回 {"state", "remaining_ms"}；票不存在或不匹配时抛 MhsError"""
        if self.lease_id is None:
            raise MhsError(0x04, 0, "本机还没接管，先 claim()")
        pl = self._transact(CMD_HEARTBEAT,
                            int(self.lease_id).to_bytes(2, "little"),
                            (RSP_HB_ACK,))
        if len(pl) < 3:
            raise MhsTimeout(f"[协议异常] HB_ACK 只有 {len(pl)} 字节")
        return {"state": STATE_TEXT.get(pl[0], str(pl[0])),
                "remaining_ms": int.from_bytes(pl[1:3], "little")}

    def release(self) -> bool:
        """主动交还控制权，回到 AUTO 模式"""
        if self.lease_id is None:
            return True            # 本来就没接管，当作成功
        lid = self.lease_id
        pl = self._transact(CMD_RELEASE, int(lid).to_bytes(2, "little"),
                            (RSP_RELEASE_ACK,))
        self.lease_id = None
        return (len(pl) >= 1 and pl[0] == 0)

    @property
    def has_lease(self) -> bool:
        return self.lease_id is not None

    # ---------------- 便利方法 ----------------
    def param_meta(self, name_or_id) -> dict:
        """从描述表里取某个参数的元信息，越界时用来告诉用户真实范围"""
        pid = self.param_id(name_or_id)
        for p in self.desc().get("params", []):
            if int(p.get("id")) == pid:
                return p
        return {}

    def hard_range(self, name_or_id):
        """返回 (min, max) 硬限值；没有 hard 字段就退回 range"""
        meta = self.param_meta(name_or_id)
        hr = meta.get("hard")
        if hr:
            return hr.get("min"), hr.get("max")
        r = meta.get("range")
        if r:
            return r.get("min"), r.get("max")
        return None, None