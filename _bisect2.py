# -*- coding: utf-8 -*-
"""二分定位：是工具集、温度还是别的"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import graph
from langgraph.prebuilt import create_react_agent
from langgraph.checkpoint.memory import MemorySaver
from langchain_ollama import ChatOllama
from config import MODEL_NAME, OLLAMA_BASE_URL


def run(label, tools, prompt, temp=0.0):
    llm = ChatOllama(model=MODEL_NAME, base_url=OLLAMA_BASE_URL, temperature=temp)
    agent = create_react_agent(llm, tools=tools, checkpointer=MemorySaver(), prompt=prompt)
    try:
        r = agent.invoke({"messages": [("user", "打开指示灯")]},
                         config={"configurable": {"thread_id": "t-" + label}, "recursion_limit": 20})
        calls = [tc["name"] for m in r["messages"]
                 if getattr(m, "tool_calls", None) for tc in m.tool_calls]
        ans = (r["messages"][-1].content or "").replace("\n", " ")[:50]
    except Exception as e:
        calls, ans = [], f"{type(e).__name__}"
    print(f"{label:28} 调用={len(calls)} {calls[:3]} 回答={ans}")


no_verdict = [t for t in graph.skill_list if t.name != "led_verdict"]
only_led = [t for t in graph.skill_list if t.name.startswith("led_")]

run("全工具 temp=0", graph.skill_list, graph.SYSTEM_PROMPT, 0.0)
run("去 led_verdict temp=0", no_verdict, graph.SYSTEM_PROMPT, 0.0)
run("全工具 temp=0.3", graph.skill_list, graph.SYSTEM_PROMPT, 0.3)
run("全工具 temp=0.7", graph.skill_list, graph.SYSTEM_PROMPT, 0.7)
run("只 led 工具 temp=0", only_led, graph.SYSTEM_PROMPT, 0.0)
run("极简 prompt temp=0", graph.skill_list, "你是助手，按用户要求调用工具。", 0.0)
