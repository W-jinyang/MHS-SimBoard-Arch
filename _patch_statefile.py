# -*- coding: utf-8 -*-
"""补丁14：graph 里补上 LED_STATE_FILE 的导入"""
from pathlib import Path

p = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\graph.py")
s = p.read_text(encoding="utf-8")
old = "from config import MODEL_NAME, OLLAMA_BASE_URL, SELF_TEST_SCRIPT, TEMPERATURE\n"
new = ("from config import (MODEL_NAME, OLLAMA_BASE_URL, SELF_TEST_SCRIPT, TEMPERATURE,\n"
       "                    LED_STATE_FILE)\n")
assert old in s
p.write_text(s.replace(old, new, 1), encoding="utf-8")
print("import 修好")
