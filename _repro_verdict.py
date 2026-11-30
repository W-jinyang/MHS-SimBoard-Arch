# -*- coding: utf-8 -*-
"""验证纯表态句：先说灯亮着，再说「我不同意你的说法」"""
import json
from pathlib import Path

from graph import agent, apply_led_fix, guard_demo, rescue_action_name

TURNS = ["打开指示灯", "我不同意你的说法", "我认可你的说法"]

cfg = {"configurable": {"thread_id": "verdict-test-2"}}
for q in TURNS:
    r = agent.invoke({"messages": [("user", q)]}, config=cfg)
    msgs = r["messages"]
    last_user = max(i for i, m in enumerate(msgs) if m.__class__.__name__ == "HumanMessage")
    seq = [tc["name"] for m in msgs[last_user:] if getattr(m, "tool_calls", None) for tc in m.tool_calls]
    raw = rescue_action_name(guard_demo(msgs[-1].content or "", msgs), msgs)[0]
    ans = apply_led_fix(raw, q, msgs)
    try:
        st = json.loads(Path("sandbox/led_state.json").read_text(encoding="utf-8")).get("state")
    except Exception:
        st = "?"
    print(f"\n[{q}]\n  本轮工具序列: {seq}\n  灯状态文件: {st}\n  模型原话: {raw}\n  最终回答: {ans}")
