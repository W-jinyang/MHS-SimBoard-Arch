# -*- coding: utf-8 -*-
"""补丁13：修 _expected_led 的子串误判（「不同意」里包含「同意」）"""
from pathlib import Path

p = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\graph.py")
s = p.read_text(encoding="utf-8")

start = s.index("def _expected_led(user_msg: str) -> str:")
end = s.index("def _current_led_state()")
new = '''def _expected_led(user_msg: str) -> str:
    """从用户原话判断他要灯亮还是灭；判断不出或模棱两可返回空串（不动手）"""
    msg = user_msg or ""
    has_off = any(w in msg for w in _LED_OFF_WORDS)
    clean = msg
    for w in ("不同意", "不认可", "不赞成"):
        clean = clean.replace(w, "")
    has_on = any(w in clean for w in _LED_ON_WORDS)
    if has_off and not has_on:
        return "off"
    if has_on and not has_off:
        return "on"
    return ""


'''
s = s[:start] + new + s[end:]
p.write_text(s, encoding="utf-8")

import importlib.util
spec = importlib.util.spec_from_file_location("ledprobe", str(p))
print("patched")
print("我不同意你的说法 ->", )
