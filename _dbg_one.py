# -*- coding: utf-8 -*-
"""单轮调试：看模型每一轮到底在说什么、调什么"""
import sys
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from graph import agent

tid = "dbg-" + str(uuid.uuid4())[:6]
try:
    r = agent.invoke({"messages": [("user", "打开指示灯")]},
                     config={"configurable": {"thread_id": tid}, "recursion_limit": 32})
except Exception as e:
    print("异常:", type(e).__name__, e)
    sys.exit(0)

for m in r["messages"]:
    k = m.__class__.__name__
    tc = [f"{t['name']}({t.get('args')})" for t in (getattr(m, "tool_calls", None) or [])]
    content = (getattr(m, "content", "") or "").replace("\n", " ")[:90]
    print(f"{k:14} | {content} | {tc}")
print("总消息:", len(r["messages"]))
