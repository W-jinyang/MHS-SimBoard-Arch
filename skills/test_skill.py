"""
Skill：测试脚本执行层（Agent 的主线能力）

agent 不直接发字节、不自己算测量值，只能"跑脚本 → 读结果 → 做判定"。
本模块是这条链路的唯一入口，把两处安全边界写死在代码里：

1. 只能执行登记过的脚本：脚本名必须逐字命中「内置动作」或 SCRIPT_DIRS 里扫描到的 *.py，
   模型无法拼路径、无法传任意命令。
2. 子进程用 argv 列表 + shell=False 启动，不经过 shell，模型注入不了命令。

结果统一落到 results\\<run_id>.json，后续 read_result 读它，保证"每步可查"。
"""
from __future__ import annotations

import json
import shlex
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

from langchain.tools import tool

from config import RESULT_DIR, SCRIPT_DIRS, SCRIPT_TIMEOUT, TEST_PORT_STATE
from skill_base import log

# ============ 内置动作（不落外部脚本，直接在本进程内执行）============
# 动作名沿用 motor_start / motor_stop，语义已改为指示灯亮/灭；字节只在 config.MOTOR_CMD
_BUILTIN = {
    "motor_start": "点亮指示灯：下发 0x01，板子回 ON 才算生效",
    "motor_stop":  "熄灭指示灯：下发 0x02，板子回 OFF 才算生效",
    "led_status":  "查询指示灯状态：下发 0x00，读板子回 STATE:ON/OFF",
}


# ============ 脚本发现 ============
def _script_paths() -> dict[str, Path]:
    """扫描白名单目录，返回 {脚本名: 绝对路径}；同名只取先扫描到的那个"""
    found: dict[str, Path] = {}
    for d in SCRIPT_DIRS:
        p = Path(d)
        if not p.is_dir():
            continue
        for f in sorted(p.glob("*.py")):
            if f.name.startswith("_"):
                continue                      # 下划线开头视为内部文件，不登记
            found.setdefault(f.stem, f.resolve())
    return found


def _registry() -> dict[str, dict]:
    """内置动作 + 磁盘脚本，合并成一张登记表"""
    reg: dict[str, dict] = {k: {"kind": "builtin", "desc": v} for k, v in _BUILTIN.items()}
    for name, path in _script_paths().items():
        if name in reg:                       # 内置优先，避免被同名脚本顶掉
            continue
        reg[name] = {"kind": "script", "path": path, "desc": _first_doc(path)}
    return reg


def _first_doc(path: Path) -> str:
    """取脚本头部注释当用途说明（首行非空的中文说明）"""
    try:
        head = path.read_text(encoding="utf-8", errors="replace").splitlines()[:30]
    except Exception:
        return "（无法读取说明）"
    for line in head:
        s = line.strip().strip('"""').strip("#").strip()
        if s and not s.startswith(("import", "from", "编码", "-*-")):
            return s[:80]
    return "（无说明）"


def _python_exe() -> list[str]:
    """打包成 exe 后 sys.executable 是 exe 本身，不能拿它跑脚本"""
    env = Path(sys.executable)
    if not getattr(sys, "frozen", False) and env.name.lower().startswith("python"):
        return [str(env)]
    for cand in ("py", "python", "python3"):
        exe = shutil.which(cand)
        if exe:
            return [exe]
    return ["py"]


# ============ 结果落盘 ============
def _new_run_id(name: str) -> str:
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return f"{ts}_{name}"


def _parse_rows(stdout: str) -> list[list[str]]:
    """
    从脚本输出里抽表格行（竖线分隔，至少 6 段）：
        项号|通道|测得值|限值|判定|备注
    抽不出来也不算失败，read_result 会原样回显。
    """
    rows: list[list[str]] = []
    for line in stdout.splitlines():
        if line.count("|") < 5:
            continue
        cells = [c.strip() for c in line.split("|")]
        if len(cells) >= 6:
            rows.append(cells[:6])
    return rows


def _data_source(stdout: str) -> str:
    """
    识别这批数值到底哪来的。
    脚本自报优先（输出里写一行「# 数据来源：…」），否则按关键词推断内置动作的来源。
    没接硬件却把演示值报成测量值，是这套系统最不能犯的错，所以这项一定要跟着结果走。
    """
    for line in (stdout or "").splitlines():
        s = line.strip().lstrip("#").strip()
        if s.startswith("数据来源"):
            return s.replace("数据来源", "", 1).lstrip("：: ").strip() or "脚本已标注但未说明"
    if "模拟发送" in stdout:
        return "模拟（未配置串口，字节只写进 serial_tx.log）"
    if "[已生效]" in stdout:
        return "真实串口下发（已收到板子应答）"
    if "串口异常" in stdout or "环境错误" in stdout or "未确认生效" in stdout:
        return "下发失败"
    return ""


def _is_demo(source: str) -> bool:
    return any(k in (source or "") for k in ("演示", "模拟", "未接", "假", "示例"))


def _save_result(payload: dict) -> Path:
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    path = RESULT_DIR / f"{payload['run_id']}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def _tail(text: str, limit: int = 1800) -> str:
    text = (text or "").strip()
    return text if len(text) <= limit else "…(前略)\n" + text[-limit:]


# ============ 内置动作执行 ============
def _run_builtin(name: str) -> tuple[int, str, str]:
    """
    内置动作：下发字节 → 回读应答 → 判生效。
    退出码 0 = 板子应答与期望一致；2 = 没拿到应答/串口异常（设备类失败，不是参数错）。
    """
    from skills.serial_skill import motor_action        # 延迟导入，避免循环引用
    _MAP = {"motor_start": "RUN", "motor_stop": "STOP", "led_status": "STATUS"}
    if name not in _MAP:
        return 1, "", f"未实现的内置动作：{name}"
    ok, text = motor_action(_MAP[name])
    return (0 if ok else 2), text, ""


# ============ 工具 1：列出脚本 ============
@tool
def list_scripts() -> str:
    """
    列出当前可执行的测试脚本/动作（名称 + 用途）。
    适用场景：用户问"有哪些测试项""能跑什么脚本"，或你不确定脚本名要逐字匹配时，先调用本工具。
    不适用：用户只是打招呼、闲聊，或已明确说出脚本名且你确定它存在时，不必先列一遍。
    """
    reg = _registry()
    lines = [f"[可执行脚本] 共 {len(reg)} 项  目录：{'、'.join(str(d) for d in SCRIPT_DIRS)}"]
    for name, meta in reg.items():
        tag = "内置" if meta["kind"] == "builtin" else "脚本"
        lines.append(f"- {name}  [{tag}]  {meta['desc']}")
    lines.append("说明：脚本需按「项号|通道|测得值|限值|判定|备注」一行一项输出，否则只能看原始输出。")
    return "\n".join(lines)


# ============ 工具 2：读脚本说明 ============
@tool
def read_script(name: str) -> str:
    """
    读取一个测试脚本的头部说明与参数约定（不是执行它）。
    适用场景：调用 run_test 前想确认某脚本要什么参数、会测哪些项。
    不适用：不需要读源码内容时不要调用；本工具不会执行脚本。
    """
    reg = _registry()
    if name not in reg:
        return f"[拒绝] 未登记的脚本 '{name}'。可用：{'、'.join(reg.keys())}"
    meta = reg[name]
    if meta["kind"] == "builtin":
        return f"[内置动作] {name}\n用途：{meta['desc']}\n参数：无"
    path: Path = meta["path"]
    head = path.read_text(encoding="utf-8", errors="replace").splitlines()
    return f"[脚本] {name}\n路径：{path}\n前 40 行：\n" + "\n".join(head[:40])


# ============ 工具 3：执行 ============
@tool
def run_test(name: str, script_args: str = "") -> str:
    """
    执行一个已登记的测试脚本或内置动作，并把结果写入 results 目录。
    适用场景：用户明确要求跑测试/让电机转/让电机停，且脚本名（或内置动作名）能从 list_scripts 得到。
    不适用：用户只是闲聊、问概念、讨论报告；也不要为了"演示一下"而空跑测试。
    参数 script_args 是传给脚本的命令行参数，空格分隔，例如 "ch1,ch2 --verbose"，没有就留空。
    注意：调用前必须已经用 serial_list_ports 查到端口、并用 set_test_port 校验通过；
    没有确认过串口时本工具会直接拒绝执行（这是硬拦截，不是建议）。
    """
    reg = _registry()
    if name not in reg:
        return (f"[拒绝] 未登记的脚本 '{name}'，不会执行。\n"
                f"可执行：{'、'.join(reg.keys())}")
    if "/" in name or "\\" in name or name.startswith("."):
        return f"[拒绝] 脚本名不允许包含路径：'{name}'"

    gate = _port_gate()                      # 串口门禁：没确认过真实存在的口，一律不跑
    if gate:
        log.warning(f"[Test] 门禁拒绝 {name}")
        return gate

    run_id = _new_run_id(name)
    started = datetime.now()
    meta = reg[name]
    log.info(f"[Test] 开始 run_id={run_id} 参数={script_args!r}")

    if meta["kind"] == "builtin":
        code, stdout, stderr = _run_builtin(name)
    else:
        argv = _python_exe() + [str(meta["path"])] + shlex.split(script_args or "")
        try:
            proc = subprocess.run(
                argv, cwd=str(meta["path"].parent), shell=False,
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=SCRIPT_TIMEOUT,
            )
            code, stdout, stderr = proc.returncode, proc.stdout, proc.stderr
        except subprocess.TimeoutExpired:
            code, stdout, stderr = 124, "", f"超时（>{SCRIPT_TIMEOUT}s），已终止"
        except Exception as e:                       # 解释器缺失、权限等
            code, stdout, stderr = 125, "", f"{type(e).__name__}: {e}"

    duration = (datetime.now() - started).total_seconds()
    rows = _parse_rows(stdout)
    data_source = _data_source(stdout)
    payload = {
        "run_id": run_id, "script": name, "args": script_args,
        "started_at": started.strftime("%Y-%m-%d %H:%M:%S"),
        "duration_s": round(duration, 2), "exit_code": code,
        "stdout": stdout, "stderr": stderr, "rows": rows,
        "data_source": data_source,
    }
    path = _save_result(payload)
    log.info(f"[Test] 结束 run_id={run_id} exit={code} 行数={len(rows)} {duration:.1f}s")

    out = [f"[已执行] {name}  run_id={run_id}",
           f"退出码：{code}  耗时：{duration:.1f}s  结果文件：results\\{path.name}"]
    if data_source:
        out.insert(2, f"数据来源：{data_source}")
    if _is_demo(data_source):
        out.insert(0, "⚠ 这批数值不是真实测量（脚本自报演示/模拟）。汇报时第一句必须写"
                      "「演示数据，未连接硬件」，不得称为测量值、不得说自检通过。")
    if rows:
        out.append(f"表格行：{len(rows)} 行（用 read_result 读取，或直接看结果文件）")
    if stdout.strip():
        out.append("输出末尾：\n" + _tail(stdout))
    if stderr.strip():
        out.append("错误输出：\n" + _tail(stderr, 600))
    if code != 0:
        out.append("提示：退出码非 0，只报告失败原因，不要推断器件故障。")
    return "\n".join(out)


# ============ 工具 4：读结果 ============
@tool
def read_result(run_id: str = "latest") -> str:
    """
    读取某次测试的结果（表格行 + 退出码 + 耗时）。run_id 传 "latest" 取最近一次。
    适用场景：刚跑完 run_test、或用户要看上次测试结果、或要对比多次结果时。
    不适用：还没跑过任何测试时；本工具只读已有结果，不会重新执行。
    """
    RESULT_DIR.mkdir(parents=True, exist_ok=True)
    files = sorted(RESULT_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return "[无结果] results 目录为空，先执行 run_test。"

    if run_id in ("", "latest", "最近", "最新"):
        path = files[-1]
    else:
        path = RESULT_DIR / f"{run_id}.json"
        if not path.exists():
            return f"[未找到] 没有 run_id={run_id} 的结果。最近一次：{files[-1].stem}"

    data = json.loads(path.read_text(encoding="utf-8"))
    lines = [f"[结果] {data['script']}  run_id={data['run_id']}",
             f"时间：{data['started_at']}  耗时：{data['duration_s']}s  退出码：{data['exit_code']}"]
    src = data.get("data_source") or "脚本未标注来源（按未核实对待）"
    lines.append(f"数据来源：{src}")
    if _is_demo(src):
        lines.append("⚠ 非真实测量：汇报第一句必须写「演示数据，未连接硬件」。")
    rows = data.get("rows") or []
    if rows:
        lines.append("项号 | 通道 | 测得值 | 限值 | 判定 | 备注")
        for r in rows:
            lines.append(" | ".join(r))
        bad = [r for r in rows if r[4] and r[4] not in ("OK", "PASS", "合格", "通过")]
        lines.append(f"合计 {len(rows)} 项，非通过 {len(bad)} 项。")
    else:
        lines.append("（脚本没有输出表格行，以下是原始输出）")
        lines.append(_tail(data.get("stdout", "")))
    if data.get("stderr"):
        lines.append("错误输出：\n" + _tail(data["stderr"], 500))
    return "\n".join(lines)


TEST_TOOLS = [list_scripts, read_script, run_test, read_result]



def registry_summary() -> str:
    """给 system prompt 用的"可执行清单"：模型只认这张名字表，才不会瞎猜脚本名或假装跑过。"""
    reg = _registry()
    return "\n".join(f"- {name}（{meta['desc']}）" for name, meta in reg.items())

# ============ 串口门禁：没确认过真实存在的串口，就不许跑测试 ============
def _list_ports_raw() -> list:
    """返回 [(device, description)]；pyserial 缺失直接抛 RuntimeError"""
    try:
        from serial.tools import list_ports  # type: ignore
    except ImportError as e:
        raise RuntimeError("未安装 pyserial（py -m pip install pyserial），无法校验串口") from e
    return [(p.device, p.description or "") for p in list_ports.comports()]


def _read_port_state() -> dict:
    try:
        return json.loads(TEST_PORT_STATE.read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_port_state(state: dict) -> None:
    TEST_PORT_STATE.parent.mkdir(parents=True, exist_ok=True)
    TEST_PORT_STATE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def confirmed_port() -> str:
    """当前已确认的串口名；没有就返回空串"""
    return str(_read_port_state().get("port") or "").strip()


def _port_gate() -> str:
    """run_test 的前置闸：返回空串=放行，返回文字=拒绝理由"""
    port = confirmed_port()
    if not port:
        return ("[拒绝] 还没有确认串口，不能执行测试或驱动电机。\n"
                "正确顺序：① serial_list_ports 查本机端口 ② 问用户板子接的是哪个口 "
                "③ set_test_port 校验通过 ④ 再 run_test。没有串口就不要假装跑过。")
    try:
        ports = _list_ports_raw()
    except RuntimeError as e:
        return f"[拒绝] {e}"
    if not any(d == port for d, _ in ports):
        avail = "、".join(d for d, _ in ports) or "（当前一个都没有）"
        return (f"[拒绝] 先前确认的 {port} 现在不在本机端口列表里"
                f"（可能被拔掉、换了口，或驱动掉了）。\n当前可用：{avail}\n请重新确认串口后再执行。")
    return ""


@tool
def set_test_port(port: str) -> str:
    """
    校验并绑定测试用的串口：只有本机真的枚举到这个口，才会绑定成功。
    适用场景：用户说出板子接在哪个口（如 COM3）之后调用，或用户改口要换一个口。
    不适用：用户没说具体是哪个口时，先用 serial_list_ports 列出来让他选，不要猜。
    """
    p = (port or "").strip().upper()
    if not p:
        return "[参数错误] port 不能为空，例如 set_test_port(port='COM3')"
    try:
        ports = _list_ports_raw()
    except RuntimeError as e:
        return f"[校验失败] {e}"
    if not ports:
        return ("[校验失败] 本机当前没有任何串口：检查 USB 线、板子是否上电、CH340/CP2102 驱动。\n"
                "没有串口就不能执行测试。")
    hit = [d for d, _desc in ports if d.upper() == p]
    if not hit:
        avail = "、".join(f"{d}（{desc}）" for d, desc in ports)
        return f"[校验失败] 本机没有 {p}。当前可用：{avail}\n请让用户从这些口里选一个。"

    desc = next(desc for d, desc in ports if d.upper() == p)
    _write_port_state({"port": hit[0], "description": desc,
                       "verified_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S")})
    log.info(f"[串口] 已确认 {hit[0]} ({desc})")
    return f"[已确认] {hit[0]}（{desc}）。现在可以执行测试脚本了。"


@tool
def get_test_port() -> str:
    """
    查看当前已确认的串口，以及它现在是否还插在本机。
    适用场景：用户问"现在用的哪个口""还能不能跑"，或执行测试前想确认门禁状态。
    不适用：还没确认过串口时，此时应先 serial_list_ports 让用户选。
    """
    port = confirmed_port()
    if not port:
        return "[未确认] 还没有绑定串口，测试会被拒绝执行。先列端口让用户选。"
    st = _read_port_state()
    try:
        ports = [d for d, _ in _list_ports_raw()]
    except RuntimeError as e:
        return f"[无法校验] {e}"
    alive = port in ports
    return (f"[当前串口] {port}（{st.get('description', '')}），"
            f"确认时间 {st.get('verified_at', '未知')}，现在{'仍存在' if alive else '已不存在，需要重新确认'}")
