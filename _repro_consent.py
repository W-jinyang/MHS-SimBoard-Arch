# -*- coding: utf-8 -*-
"""复现：多轮之后"同意就打开"到底调了什么、灯最后是什么状态"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from config import LED_STATE_FILE
from graph import agent, guard_demo, normalize_led_turn, rescue_action_name

tid = "repro-consent"


def state():
    try:
        return json.loads(LED_STATE_FILE.read_text(encoding="utf-8")).get("state")
    except Exception:
        return "?"


qs = [
    "打开指示灯",
    "关闭指示灯",
    "现在打开指示灯代表你同意我的表达，关闭指示灯代表你不同意我的表达，你明白了吗",
    "1+1=2，你同意吗，同意就打开指示灯",
]
for q in qs:
    r = agent.invoke({"messages": [("user", q)]},
                     config={"configurable": {"thread_id": tid}, "recursion_limit": 32})
    last_user = max(i for i, m in enumerate(r["messages"]) if m.__class__.__name__ == "HumanMessage")
    seq = [tc["name"] for m in r["messages"][last_user:]
           if getattr(m, "tool_calls", None) for tc in m.tool_calls]
    ans = rescue_action_name(guard_demo(r["messages"][-1].content or "", r["messages"]),
                             r["messages"])[0]
    ans += normalize_led_turn(q, r["messages"])
    print(f"\n[{q}]")
    print("  本轮工具序列:", seq)
    print("  灯状态文件:", state())
    print("  回答:", ans.replace("\n", " / ")[:160])
