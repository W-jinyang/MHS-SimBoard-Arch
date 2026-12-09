# -*- coding: utf-8 -*-
"""
Skill：MHS-Lite 设备协议 —— 设备自描述 + 受控读写

和 led_skill 的区别：
    led_skill   走旧单字节协议（0x01/0x02/0x00），只能开关灯
    mhs_skill   走 MHS-Lite（0x7E 帧 + CRC16），能先问"你是谁"、
                再拉参数表、再按参数 id 读写 —— 换一块板子不用改代码

模型在这里只能做三件事：选工具、填参数名、填数值。
拼帧、算 CRC、等应答全在 mhs_lite 里做死，模型碰不到一个字节。

设备拒绝（比如越界）会原样返回给模型，并附上设备的真实允许范围。
模型必须如实转述"被拒绝"，不能自己说成"已设置成功"。
"""
from __future__ import annotations

import time

from langchain.tools import tool

from config import SERIAL_BAUD
from skill_base import log
import mhs_lite
from mhs_lite import MhsDevice, MhsError, MhsTimeout

# 越界被拒记录：{参数名: (被拒的值, 时间)}
# 目的：模型把用户要的 300 偷偷改成 90 再试，必须拦住
_refused: dict = {}

# 租约状态必须放模块级：_open() 每次都是新的 MhsDevice 实例，
# 串口用完就关，实例上的 lease_id 活不过一次工具调用。
HOST_ID = 0x4147454E          # "AGEN"，接管方标识，方便设备端排查是谁占着
_lease = {"id": None, "ms": 30000, "expire": 0.0}


def _bind(dev) -> None:
    """把全局租约贴到这次连接上；快到期就顺手续一次。

    这样任何工具调用都等于一次心跳 —— Agent 在干活本身就证明它还活着。
    """
    if _lease["id"] is None:
        return
    if time.time() >= _lease["expire"]:
        _lease["id"] = None           # 本地判定已过期，别再拿废票去撞
        return
    dev.lease_id = _lease["id"]
    if _lease["expire"] - time.time() < _lease["ms"] / 3.0:
        try:
            r = dev.heartbeat()
            _lease["expire"] = time.time() + r["remaining_ms"] / 1000.0
            log.info("[MHS] 自动续租 lease_id=%s 剩余 %sms" % (_lease["id"], r["remaining_ms"]))
        except Exception:
            _lease["id"] = None       # 续不上就当丢票，让上层重新 claim


# ---------------- 底层：找端口 ----------------
def _port() -> str:
    """复用 test_skill 的串口门禁：没确认过真实存在的口，一律不动硬件"""
    from skills.test_skill import _port_gate
    gate = _port_gate()
    if gate:
        raise RuntimeError(gate)
    from skills.serial_skill import current_port
    name = current_port()
    if not name:
        raise RuntimeError("[没有串口] 先在界面确认板子接在哪个口（set_test_port），再操作。")
    return name


def _open():
    dev = MhsDevice(_port(), baud=SERIAL_BAUD)
    _bind(dev)                        # 有票就自动带上，快到期顺手续
    return dev


def _fmt_timeout(e) -> str:
    return (f"[通信失败] {e}\n"
            f"排查顺序：① 板子上电后灯是否闪一下（固件在跑）"
            f" ② 模块 TXD 是否接 PA10、RXD 是否接 PA9（交叉）"
            f" ③ 波特率是否 {SERIAL_BAUD} ④ 串口助手是否占着 COM 口。")


def _fmt_refuse(e: MhsError, dev: MhsDevice | None, param: str = "") -> str:
    """把设备返回的错误码翻译成对用户有用的句子，特别是越界要给真实范围"""
    base = str(e)
    if e.code == 0x07 and param and dev is not None:
        lo, hi = dev.hard_range(param)
        if lo is not None:
            base += (f"\n设备允许 {param} 的取值范围是 {lo} ~ {hi}，你给的值不在其中。**旧值没有被改动。**\n"
                     f"请如实告诉用户：他要求的这个数值超出范围、没有被写入。"
                     f"不要自作主张改成别的数值再写一次。")
    if e.code == 0x05:
        base += "\n这个参数不存在，或者是只读的（比如 uptime_s / err_crc / fw_ver）。"
    if e.code == 0x03:
        base += (f"\n设备已经被别的上位机接管了（当前票号 {getattr(e, 'detail', 0)}）。"
                 f"要么等它超时自动释放，要么先让对方 mhs_release。")
    if e.code == 0x04:
        base += ("\n本机当前没有有效租约。设备被人接管期间，写参数必须先 mhs_claim 拿到票；"
                 "如果刚接管过，可能是租约已超时，重新 mhs_claim 一次。")
    return base


# ---------------- 工具 ----------------
@tool
def mhs_probe() -> str:
    """探测串口上的板子：它是什么型号、固件版本多少、支持哪些命令、参数表指纹。
    这是和板子对话的第一步，不改变任何状态，最安全。
    适用：用户问"接的是什么板子/型号/固件版本/板子在线吗"，或准备读写参数前先确认设备。
    不适用：用户只是想开关灯（用 led_on / led_off）。"""
    try:
        with _open() as dev:
            info = dev.probe()
            ver = info["fw_ver"]
            # 固件已知缺陷：PROBE_ACK 的 fw_ver 字段只发了低 16 位，
            # 而 FW_VER=0x00010000 高位全丢 -> 显示成 0.0.0。
            # 这里不重烧固件，改用参数表里的 fw_ver（int32，是完整的）补上。
            if info.get("fw_ver_raw") == 0:
                try:
                    raw = dev.read(dev.param_id("fw_ver"))
                    if raw:
                        ver = f"{raw >> 16}.{(raw >> 8) & 0xFF}.{raw & 0xFF}"
                except Exception:
                    pass
            try:
                d = dev.desc()
                model = d.get("device", {}).get("model", "未知型号")
                nparam = len(d.get("params", []))
            except Exception:
                model, nparam = "（参数表拉取失败）", 0
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    return (f"[设备在线] {model}\n"
            f"dev_id：{info['dev_id']}（0x{info['dev_id']:04X}）\n"
            f"硬件版本：{info['hw_rev']}　固件版本：{ver}\n"
            f"支持的能力：{', '.join(info['capabilities']) or '无'}\n"
            f"参数表 CRC32：0x{info['desc_crc32']:08X}　共 {nparam} 个参数")


@tool
def mhs_desc() -> str:
    """拉取并显示板子的完整参数表：每个参数的 id、名字、读写权限、取值范围。
    板子会把这 2000 多字节的说明书分块发过来，主机用 CRC32 校验后才算数。
    适用：用户问"板子有哪些参数/能设置什么/这个板子怎么用"，或在读写前想知道有哪些参数。
    不适用：只是想知道型号（用 mhs_probe）。"""
    try:
        with _open() as dev:
            d = dev.desc()
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    dev_info = d.get("device", {})
    lines = [f"[参数表] {dev_info.get('model', '?')}　固件 {dev_info.get('fw_ver', '?')}　"
             f"状态：{'/'.join(d.get('states', []))}", ""]
    umap = {"times": " 次", "count": " 次", "s": " 秒", "%": " %"}
    for p in d.get("params", []):
        acc = "可读写" if p.get("access") == "rw" else "只读"
        hr = p.get("hard")
        if hr:
            rng = f"{hr.get('min')} ~ {hr.get('max')}"
        elif p.get("range"):
            rng = f"{p['range'].get('min')} ~ {p['range'].get('max')}"
        else:
            rng = "—"
        u = p.get("unit") or ""
        unit = umap.get(u, (" " + u) if u else "")
        lines.append(f"  [{p.get('id')}] {p.get('name')}　{acc}　范围 {rng}{unit}")
        note = p.get("notes")
        if note:
            lines.append(f"       {note}")
    return "\n".join(lines)


@tool
def mhs_read(param: str = "led_state") -> str:
    """读板上一个参数的值。param 可以是参数名（如 led_state、pwm_duty、uptime_s），也可以是 id（如 1、6）。
    适用：用户问"灯现在亮着吗/占空比多少/板子开了多久/出过几次 CRC 错"。
    不适用：用户要改参数（用 mhs_write）。"""
    try:
        with _open() as dev:
            pid = dev.param_id(param)
            val = dev.read(pid)
            meta = dev.param_meta(pid)
    except KeyError as e:
        return f"[参数错误] {e.args[0]}。可以用 mhs_desc 查看这块板子有哪些参数。"
    except MhsError as e:
        return _fmt_refuse(e, None, param)
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    name = meta.get("name", str(pid))
    unit = meta.get("unit") or ""
    note = ""
    if name == "fw_ver":
        note = f"（0x{val:06X} 表示 {val >> 16}.{(val >> 8) & 0xFF}.{val & 0xFF}）"
    return f"[读到] {name}（id={pid}）= {val}{unit}{note}"


@tool
def mhs_write(param: str = "", value: int = 0) -> str:
    """写板上一个参数。param 可以是参数名（led_state、blink_times、pwm_duty）或 id。
    例：把灯点亮 -> mhs_write(param="led_state", value=1)；把占空比设成 90 -> mhs_write(param="pwm_duty", value=90)。
    设备会做六步校验，越界会回 ERR_LIMIT 并且不改动旧值 —— 这时必须如实告诉用户"你要求的 N 超范围，没写进去"，
    绝对不许把数值改成别的"差不多"的数再试一次，那等于替用户改了需求。
    适用：用户明确要改变板子上的某个数值。
    不适用：只想知道当前值（用 mhs_read）；只想开灯关灯（led_on / led_off 更直接）。"""
    p = (param or "").strip()
    if not p:
        return "[参数错误] 必须指定 param，例如 led_state / blink_times / pwm_duty"

    # 刚被拒过又换个数字来试 —— 这是模型自己的主意，不是用户改了口
    prev = _refused.get(p)
    if prev and (time.time() - prev[1]) < 2.0 and prev[0] != value:
        # 每次被拦都要续期：模型会连续试探把时间窗熬过去
        _refused[p] = (prev[0], time.time())
        return (f"[拒绝重试] 刚才把 {p} 设成 {prev[0]} 已经被设备拒绝。"
                f"现在换成 {value} 再写没有意义——用户要的是 {prev[0]}，不是 {value}。\n"
                f"请直接如实告诉用户：{prev[0]} 超出设备允许范围，没有被写入。")

    try:
        with _open() as dev:
            pid = dev.param_id(p)
            meta = dev.param_meta(pid)
            name = meta.get("name", p)
            before = None
            try:
                before = dev.read(pid)
            except Exception:
                pass
            res = dev.write(pid, value)
    except KeyError as e:
        return f"[参数错误] {e.args[0]}。可以用 mhs_desc 查看这块板子有哪些参数。"
    except MhsError as e:
        if e.code == 0x07:                     # 只为"越界"记住这次的数值
            _refused[p] = (value, time.time())
        # 越界 / 只读：把设备的真实范围一并告诉用户
        try:
            with _open() as dev:
                return _fmt_refuse(e, dev, p)
        except Exception:
            return _fmt_refuse(e, None, p)
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    unit = meta.get("unit") or ""
    _refused.pop(p, None)                      # 写成功了，清掉拒绝记录
    tail = ""
    if before is not None and before == res["value"]:
        return (f"[已生效] {name}本来就是 {res['value']}{unit}，无需改动"
                f"（设备已回读确认，result=OK）。")
    if before is not None and before != res["value"]:
        tail = f"（原值 {before}{unit} -> 新值 {res['value']}{unit}）"
    elif before is not None:
        tail = f"（值未变化，仍是 {res['value']}{unit}）"

    log.info(f"[MHS] write {name}={value} -> 回读 {res['value']} state={res['state']}")
    return (f"[已生效] {name}（id={pid}）已写成 {res['value']}{unit}{tail}\n"
            f"设备回读确认：result=OK　设备状态={res['state']}")

# ---------------- 租约工具（二期） ----------------
@tool
def mhs_claim(lease_seconds: int = 60) -> str:
    """接管设备，拿到独占写权限（租约）。接管成功后本机写参数才不会被设备拒绝。
    适用：用户说「接管设备」「让我控制板子」「我要开始调参数」「把控制权拿过来」。
    不适用：只是读参数（mhs_read 不需要接管）、只是开关灯（led_on/led_off）。
    lease_seconds 是租约时长，默认 60 秒（设备上限）；期间每次工具调用都会自动续租，用完记得 mhs_release。"""
    ms = max(500, min(60000, int(lease_seconds) * 1000))
    try:
        with _open() as dev:
            r = dev.claim(lease_ms=ms, host_id=HOST_ID)
    except MhsError as e:
        if e.code == 0x03:
            return (f"[接管失败] 设备已被别的上位机占着（票号 {getattr(e, 'detail', 0)}）。"
                    f"等它超时释放，或让对方 mhs_release 之后再试。")
        return _fmt_refuse(e, None)
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    _lease["id"] = r["lease_id"]
    _lease["ms"] = ms
    _lease["expire"] = time.time() + ms / 1000.0
    log.info(f"[MHS] claim ok lease_id={r['lease_id']} ms={ms}")

    snap = r.get("snapshot", {})
    lines = [f"[已接管] 票号 lease_id={r['lease_id']}，租约 {ms // 1000} 秒，设备状态={r['state']}",
             f"接管时参数快照："]
    for k, v in snap.items():
        lines.append(f"  {k} = {v}")
    lines.append("在这期间写参数会自动带上票；板子现在不会再接受别人的写请求。")
    return "\n".join(lines)


@tool
def mhs_heartbeat() -> str:
    """手动续租一次，返回设备状态和剩余租约时间。
    正常情况下每次工具调用都会自动续租，这个只在排查「票还在不在」时用。
    适用：用户问「租约还有多久」「还控制着板子吗」。"""
    if _lease["id"] is None:
        return "[没有租约] 本机当前没有接管设备。要控制就先 mhs_claim。"
    try:
        with _open() as dev:
            if dev.lease_id is None:
                return ("[租约已过期] 设备那边这张票已经作废了（超过租约时长没续上）。"
                        "需要控制的话重新 mhs_claim。")
            r = dev.heartbeat()
    except MhsError as e:
        _lease["id"] = None
        return _fmt_refuse(e, None)
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    _lease["expire"] = time.time() + r["remaining_ms"] / 1000.0
    return (f"[续租成功] 票号 {_lease['id']}，设备状态={r['state']}，"
            f"剩余 {r['remaining_ms']} 毫秒")


@tool
def mhs_release() -> str:
    """交还设备控制权，立刻回到 AUTO 模式 —— 之后任何人都能写，串口助手也能直接操作。
    适用：用户说「放手」「交还」「我调完了」「结束接管」「把板子还回来」。
    用完设备务必交还，不然要等租约自然超时（默认 30 秒）。"""
    if _lease["id"] is None:
        return "[无需操作] 本机本来就没有接管设备。"
    lid = _lease["id"]
    try:
        with _open() as dev:
            dev.lease_id = lid          # 强制带上旧票，_bind 可能已经把它清了
            ok = dev.release()
    except MhsError as e:
        _lease["id"] = None
        return _fmt_refuse(e, None)
    except RuntimeError as e:
        return _fmt_timeout(e) if isinstance(e, MhsTimeout) else str(e)

    _lease["id"] = None
    log.info(f"[MHS] release lease_id={lid} ok={ok}")
    if ok:
        return f"[已交还] 票号 {lid} 已归还，设备回到 AUTO 模式，任何人都能写。"
    return f"[交还异常] 设备没有确认成功（票号 {lid}），但本机已放弃该票。可重新 mhs_claim。"


@tool
def mhs_lease_status() -> str:
    """查看本机当前的租约状态：有没有票、票号多少、还剩几秒。
    适用：用户问「现在是我在控制吗」「租约还有多久」。"""
    if _lease["id"] is None:
        return "[没有租约] 本机当前没有接管设备（AUTO 模式，谁都能写）。"
    left = max(0.0, _lease["expire"] - time.time())
    if left <= 0:
        return f"[已过期] 票号 {_lease['id']} 已经超时作废。需要控制就重新 mhs_claim。"
    return f"[持有中] 票号 {_lease['id']}，还剩约 {left:.1f} 秒，每次操作会自动续租。"
