# -*- coding: utf-8 -*-
"""补丁17：把两个调用方的 import 换成 apply_led_fix"""
from pathlib import Path

root = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py")
for rel in ("main.py", "web/app_server.py"):
    p = root / rel
    s = p.read_text(encoding="utf-8")
    s = s.replace("from graph import agent, guard_demo, normalize_led_turn, rescue_action_name",
                  "from graph import agent, apply_led_fix, guard_demo, rescue_action_name")
    p.write_text(s, encoding="utf-8")
    print(rel, "apply_led_fix" in s)
