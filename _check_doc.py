# -*- coding: utf-8 -*-
from pathlib import Path

p = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\CSDN_7B本地模型驱动电路板测试系统.md")
t = p.read_text(encoding="utf-8")
print("字符数:", len(t))
print("中文字数约:", sum(1 for c in t if "\u4e00" <= c <= "\u9fff"))
for k in ("qwen2.5:7b", "apply_led_fix", "PC13", "0x0271", "COM5"):
    print(k, "->", t.count(k))
print("代码块:", t.count("```") // 2)
