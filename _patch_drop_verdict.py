# -*- coding: utf-8 -*-
"""补丁9：移除 led_verdict（与全量工具同注册会触发 led_on 死循环）"""
from pathlib import Path

ROOT = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py")

# ---------- led_skill：删掉 led_verdict 定义 ----------
p = ROOT / "skills" / "led_skill.py"
s = p.read_text(encoding="utf-8")
start = s.find("# ============ 工具：语义表态")
end = s.find("# ============ 工具：循环闪烁")
assert start != -1 and end != -1
s = s[:start] + s[end:]
p.write_text(s, encoding="utf-8")
print("led_skill 去 verdict:", "led_verdict" not in s)

# ---------- __init__：取消注册 ----------
p = ROOT / "skills" / "__init__.py"
s = p.read_text(encoding="utf-8")
s = s.replace("from .led_skill import (led_on, led_off, led_toggle, led_status,\n"
              "                        led_blink, led_verdict)",
              "from .led_skill import led_on, led_off, led_toggle, led_status, led_blink")
s = s.replace("    led_verdict,\n", "")
p.write_text(s, encoding="utf-8")
print("去注册:", "led_verdict" not in s)

# ---------- prompt：B11 改成不依赖该工具的说法 ----------
p = ROOT / "graph.py"
s = p.read_text(encoding="utf-8")
s = s.replace(
    '    "B11. 用亮灭表态（同意/不同意）时，调用表态工具一次即可，不要先亮再灭演示一遍。\\n"',
    '    "B11. 用亮灭表态（同意/不同意）时，只按结论调用一次：同意就点亮，不同意就熄灭；'
    '不要先亮再灭演示一遍。\\n"',
)
p.write_text(s, encoding="utf-8")
print("B11:", "不要先亮再灭演示一遍" in s)
