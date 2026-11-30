# -*- coding: utf-8 -*-
"""补丁12：兜底再加一条——纯表态句不动灯、且灯的状态与结论不符时，按结论摆正"""
from pathlib import Path

p = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\graph.py")
s = p.read_text(encoding="utf-8")
i = s.index("# ---- 第三道兜底")
head = s[:i]

tail = '''# ---- 第三道兜底：本轮没动手、或动手方向不对时，按用户原话把灯摆正 ----
_LED_ON_WORDS = ("同意", "认可", "赞成", "打开", "点亮", "亮着", "亮起", "开着")
_LED_OFF_WORDS = ("不同意", "不认可", "不赞成", "关闭", "熄灭", "关掉", "灭着")
_LED_CMD_HINTS = ("就", "请", "帮我", "现在", "立刻", "马上")
_LED_VERDICT_WORDS = ("同意", "不同意", "认可", "不认可", "赞成", "不赞成")


def _expected_led(user_msg: str) -> str:
    """从用户原话判断他要灯亮还是灭；判断不出或模棱两可返回空串（不动手）"""
    msg = user_msg or ""
    off = any(w in msg for w in _LED_OFF_WORDS)
    on = any(w in msg for w in _LED_ON_WORDS)
    if off and not on:
        return "off"
    if on and not off:
        return "on"
    return ""


def _current_led_state() -> str:
    """读 sandbox\\led_state.json 里的最后一个已知状态（on/off/空）"""
    try:
        import json
        data = json.loads(Path(LED_STATE_FILE).read_text(encoding="utf-8"))
        return (data.get("state") or "").lower()
    except Exception:
        return ""


def normalize_led_turn(user_msg: str, messages) -> str:
    """
    7B 在这一类句子上会走三个极端：
      A. 同一轮连调 led_on + led_off「演示一遍」，互相抵消，灯最后是灭的（它却说已打开）；
      B. 干脆一次都不调，直接回答「已打开指示灯」；
      C. 只表态、不动灯，但灯的真实状态与结论相反。
    这里在本轮结束后统一兜住（只认亮/灭两个方向，判断不出语义就不碰硬件）：
      · 有指示灯动作但方向与用户原话相反 / 亮灭抵消 → 按原话重新摆正；
      · 一个动作都没有，但用户话里带明确指令（就/请/帮我/现在…）→ 替它执行一次；
      · 一个动作都没有，是纯表态句（同意/不同意/认可…）且灯的状态与结论不符 → 摆正。
    返回给用户看的补充说明；不需要补时返回空串。
    """
    try:
        last_user = 0
        for i, m in enumerate(messages):
            if m.__class__.__name__ == "HumanMessage":
                last_user = i
        names = [tc["name"] for m in messages[last_user:]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
    except Exception:
        return ""

    want = _expected_led(user_msg)
    if not want:
        return ""

    led_calls = [n for n in names if n in ("led_on", "led_off", "led_toggle")]
    on_n, off_n = led_calls.count("led_on"), led_calls.count("led_off")
    last_dir = ""
    if led_calls and led_calls[-1] in ("led_on", "led_off"):
        last_dir = "on" if led_calls[-1] == "led_on" else "off"

    msg = user_msg or ""
    conflict = bool(on_n and off_n) or (last_dir and last_dir != want)
    missing = (not led_calls) and any(h in msg for h in _LED_CMD_HINTS)
    verdict = (not led_calls) and any(w in msg for w in _LED_VERDICT_WORDS) \\
        and _current_led_state() not in ("", want)

    if not (conflict or missing or verdict):
        return ""

    from skills.led_skill import led_off, led_on
    if on_n and off_n:
        why = "同一轮里亮灭互相抵消"
    elif conflict:
        why = "这一轮动作方向与你的原话相反"
    elif missing:
        why = "这一轮没有真的执行"
    else:
        why = "这一轮只表了态、灯的实际状态和结论不符"
    log.warning(f"[兜底] {why}（on={on_n}, off={off_n}），按原话摆正为 {want}")

    res = led_on.invoke({}) if want == "on" else led_off.invoke({})
    word = "点亮" if want == "on" else "熄灭"
    if "已生效" not in res:
        return f"\\n\\n（{why}，按你的原话应该{word}，但板子没有应答，先检查串口连接）"
    return f"\\n\\n（{why}，已按你的原话重新{word}指示灯，板子已应答 {want.upper()}）"
'''

p.write_text(head + tail, encoding="utf-8")
print("patched:", "LED_VERDICT_WORDS" in tail)
