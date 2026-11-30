# -*- coding: utf-8 -*-
"""补丁15：graph 里补 pathlib.Path 导入"""
from pathlib import Path

p = Path(r"C:\Users\17745\AppData\Local\Programs\agent.py\graph.py")
s = p.read_text(encoding="utf-8")
if "from pathlib import Path" not in s:
    s = s.replace("import re\n", "import re\nimport json\nfrom pathlib import Path\n", 1)
    p.write_text(s, encoding="utf-8")
    print("已补 Path/json 导入")
else:
    print("已存在，跳过")
