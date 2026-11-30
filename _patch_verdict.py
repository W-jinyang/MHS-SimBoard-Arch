# -*- coding: utf-8 -*-
"""补丁8：语义表态工具 led_verdict + 一轮只做一个动作 + 抵消兜底"""
from pathlib import Path

ROOT = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py")

# ---------- 1. led_skill：加 led_verdict ----------
p = ROOT / "skills" / "led_skill.py"
s = p.read_text(encoding="utf-8")
s = s.replace(
    '# ============ 工具：循环闪烁 ============',
    '''# ============ 工具：语义表态（同意=亮 / 不同意=灭）============
@tool
def led_verdict(agree: bool = True) -> str:
    """用指示灯的亮灭表达"同意 / 不同意"：agree=True 点亮，agree=False 熄灭。
    适用：用户约定"同意就亮、不同意就灭"，或问"你同意吗"并要求用灯表态。
    不适用：用户只是说明这条约定、没有要你真表态时，不要调用；
    只是要开灯或关灯时用 led_on / led_off，不要用本工具。
    一次调用只做一个动作，不会再补一个反动作。"""
    return _single("RUN" if agree else "STOP")


# ============ 工具：循环闪烁 ============''',
)
p.write_text(s, encoding="utf-8")
print("led_verdict:", "def led_verdict" in s)

# ---------- 2. 注册 ----------
p = ROOT / "skills" / "__init__.py"
s = p.read_text(encoding="utf-8")
s = s.replace("from .led_skill import led_on, led_off, led_toggle, led_status, led_blink",
              "from .led_skill import (led_on, led_off, led_toggle, led_status,\n"
              "                        led_blink, led_verdict)")
s = s.replace("    led_blink,\n]", "    led_blink,\n    led_verdict,\n]")
p.write_text(s, encoding="utf-8")
print("register:", "led_verdict" in s and s.count("led_verdict") >= 2)

# ---------- 3. prompt：B9/B10/B11 ----------
p = ROOT / "graph.py"
s = p.read_text(encoding="utf-8")
old = ('    "B8. 用户问指示灯当前状态时，必须调用查询工具拿到板子应答再回答；"\n'
       '    "不得凭上一轮对话、状态文件或记忆推断状态，也不得编造「来源」。\\n"')
new = old + (
    '    "B9. 一句话里只是说明约定（例如「亮代表同意、灭代表不同意」）时，不要真的去开关灯，"\n'
    '    "只在用户要你表态时动作。\\n"'
    '    "B10. 一条指令只做一个动作：说打开就只调点亮，说关闭就只调熄灭；"\n'
    '    "同一轮里禁止又点亮又熄灭，那会互相抵消，灯最后是不对的。\\n"'
    '    "B11. 用亮灭表态（同意/不同意）时，调用表态工具一次即可，不要先亮再灭演示一遍。\\n"'
)
assert old in s
s = s.replace(old, new)

# ---------- 4. 抵消兜底 ----------
s += '''

# ---- 第三道兜底：同一轮里亮灭互相抵消，按用户原话把灯摆正 ----
_LED_ON_WORDS = ("同意", "认可", "赞成", "打开", "点亮", "亮着", "亮起", "开着")
_LED_OFF_WORDS = ("不同意", "不认可", "不赞成", "关闭", "熄灭", "关掉", "灭着")


def _expected_led(user_msg: str) -> str:
    """从用户原话猜他到底想要灯亮还是灭；判断不出返回空串（不动手）"""
    msg = user_msg or ""
    off = any(w in msg for w in _LED_OFF_WORDS)
    on = any(w in msg for w in _LED_ON_WORDS)
    if off and not on:
        return "off"
    if on and not off:
        return "on"
    return ""


def normalize_led_turn(user_msg: str, messages) -> str:
    """
    7B 会把「打开代表同意、关闭代表不同意」理解成"演示一遍"，同一轮连调 led_on + led_off，
    两个动作互相抵消，灯最后一定是灭的，而它还在回答里说"已打开"。
    这里在本轮结束后检查：只要既点亮又熄灭过，就按用户原话重新摆正一次。
    返回给用户看的补充说明（不需要补时返回空串）。只认指示灯三个动作，不碰别的。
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

    on_n, off_n = names.count("led_on"), names.count("led_off")
    if not (on_n and off_n):
        return ""

    want = _expected_led(user_msg)
    if not want:
        return ""

    from skills.led_skill import led_off, led_on
    log.warning(f"[兜底] 本轮亮灭抵消（on={on_n}, off={off_n}），按原话摆正为 {want}")
    res = led_on.invoke({}) if want == "on" else led_off.invoke({})
    if "已生效" not in res:
        return f"\\n\\n（注意到这一轮里灯被点亮又熄灭，抵掉了；想按你说的重新{'点亮' if want == 'on' else '熄灭'}，但没有收到板子应答：{res.splitlines()[0]}）"
    return f"\\n\\n（这一轮里灯被点亮又熄灭、互相抵消了，已按你的原话重新{'点亮' if want == 'on' else '熄灭'}，板子已应答）"
'''
p.write_text(s, encoding="utf-8")
print("normalize:", "def normalize_led_turn" in s, "| B11:", "B11." in s)

# ---------- 5. 两个入口接入 ----------
p = ROOT / "main.py"
s = p.read_text(encoding="utf-8")
s = s.replace("from graph import agent, guard_demo, rescue_action_name",
              "from graph import agent, guard_demo, normalize_led_turn, rescue_action_name")
s = s.replace(
    '''        answer, rescued = rescue_action_name(answer, result["messages"])
        if rescued:
            print(f"  [代码兜底执行] {rescued['args']}")
            log.warning(f"[兜底] 已代为执行 {rescued['name']} {rescued['args']}")''',
    '''        answer, rescued = rescue_action_name(answer, result["messages"])
        if rescued:
            print(f"  [代码兜底执行] {rescued['args']}")
            log.warning(f"[兜底] 已代为执行 {rescued['name']} {rescued['args']}")
        answer += normalize_led_turn(user_query, result["messages"])''',
)
p.write_text(s, encoding="utf-8")
print("main:", "normalize_led_turn" in s)

p = ROOT / "web" / "app_server.py"
s = p.read_text(encoding="utf-8")
s = s.replace("from graph import agent, guard_demo, rescue_action_name",
              "from graph import agent, guard_demo, normalize_led_turn, rescue_action_name")
s = s.replace(
    '''    if rescued:
        tools.append(rescued)          # 兜底执行也进轨迹，界面上看得见''',
    '''    if rescued:
        tools.append(rescued)          # 兜底执行也进轨迹，界面上看得见
    answer += normalize_led_turn(message, result["messages"])''',
)
p.write_text(s, encoding="utf-8")
print("server:", "normalize_led_turn" in s)
