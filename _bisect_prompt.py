# -*- coding: utf-8 -*-
"""二分定位：哪条 prompt 规则让模型死循环调 led_on"""
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import graph
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver

BASE = graph.SYSTEM_PROMPT
B9 = '    "B9. 一句话里只是说明约定（例如「亮代表同意、灭代表不同意」）时，不要真的去开关灯，"\n    "只在用户要你表态时动作。\\n"\n'
B10 = ('    "B10. 一条指令只做一个动作：说打开就只调点亮，说关闭就只调熄灭；"\n'
       '    "同一轮里禁止又点亮又熄灭，那会互相抵消，灯最后是不对的。\\n"\n')
B11 = '    "B11. 用亮灭表态（同意/不同意）时，调用表态工具一次即可，不要先亮再灭演示一遍。\\n"\n'


def strip(text, *rules):
    t = text
    for r in rules:
        t = t.replace(r, "")
    return t


cases = {
    "全部保留(现状)": BASE,
    "去掉B11": strip(BASE, B11),
    "去掉B9+B11": strip(BASE, B9, B11),
    "只去掉B10": strip(BASE, B10),
    "全去掉B9/B10/B11": strip(BASE, B9, B10, B11),
}

for label, prompt in cases.items():
    agent = create_react_agent(graph.llm, tools=graph.skill_list,
                               checkpointer=MemorySaver(), prompt=prompt)
    tid = "bis-" + re.sub(r"\W", "", label)
    try:
        r = agent.invoke({"messages": [("user", "打开指示灯")]},
                         config={"configurable": {"thread_id": tid}, "recursion_limit": 20})
        calls = [tc["name"] for m in r["messages"]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
        ans = (r["messages"][-1].content or "").replace("\n", " ")[:60]
    except Exception as e:
        calls, ans = [], f"{type(e).__name__}: {str(e)[:40]}"
    print(f"{label:16} 调用={len(calls)}次 {calls[:4]} 回答={ans}")
